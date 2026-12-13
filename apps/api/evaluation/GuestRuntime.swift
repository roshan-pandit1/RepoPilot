// Dedicated offline guest. Bootstrap is embedded at build time; stdin is never a guest console.
import CryptoKit
import Darwin
import Foundation
import Virtualization

enum Failure: Error { case invalidArtifact, invalidFrame, guestFailed }

func log(_ text: String) { FileHandle.standardError.write(Data((text + "\n").utf8)) }

// APFS private copy, unlinked before hashing. Keep the exact open inode for the lifetime of the VM.
func pin<H: HashFunction>(_ url: URL, _ hash: H, _ expected: String) throws -> FileHandle {
    let base = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    guard mkdir(base.path, 0o700) == 0 else { throw Failure.invalidArtifact }
    defer { _ = rmdir(base.path) }
    let copy = base.appendingPathComponent("artifact")
    guard clonefile(url.path, copy.path, UInt32(CLONE_NOFOLLOW)) == 0 else { throw Failure.invalidArtifact }
    defer { _ = unlink(copy.path) }
    let fd = open(copy.path, O_RDONLY | O_NOFOLLOW | O_CLOEXEC)
    guard fd >= 0 else { throw Failure.invalidArtifact }
    let file = FileHandle(fileDescriptor: fd, closeOnDealloc: true)
    var info = stat()
    guard unlink(copy.path) == 0, fstat(fd, &info) == 0, info.st_mode & S_IFMT == S_IFREG,
          info.st_nlink == 0 else { throw Failure.invalidArtifact }
    guard fcntl(fd, F_NOCACHE, 1) == 0 else { throw Failure.invalidArtifact }
    var digest = hash
    while let block = try file.read(upToCount: 4 << 20), !block.isEmpty { digest.update(data: block) }
    guard digest.finalize().map({ String(format: "%02x", $0) }).joined() == expected
        else { throw Failure.invalidArtifact }
    try file.seek(toOffset: 0)
    return file
}

func exact(_ fd: Int32, size: Int) throws -> Data {
    var buf = [UInt8](repeating: 0, count: size)
    try buf.withUnsafeMutableBytes { raw in
        var pos = 0
        while pos < size {
            let n = read(fd, raw.baseAddress!.advanced(by: pos), size-pos)
            if n < 0 && errno == EINTR { continue }
            guard n > 0 else { throw Failure.invalidFrame }
            pos += n
        }
    }
    return Data(buf)
}

func frame(_ fd: Int32) throws -> Data {
    let prefix = try exact(fd, size: 4)
    let size = prefix.reduce(0) { ($0 << 8) | Int($1) }
    guard size > 0 && size <= 98304 else { throw Failure.invalidFrame }
    return prefix + (try exact(fd, size: size))
}

final class Runtime: NSObject, VZVirtualMachineDelegate {
    let vm: VZVirtualMachine
    let consoleIn: Pipe
    let consoleOut: Pipe
    let pins: [FileHandle]
    let metadata: Bool
    var relayComplete = false
    var started = false
    var tail = ""
    var sent = false
    var connecting = false
    var finished = false

    init(arguments args: [String]) throws {
        // A controlled-only build cannot attach runtime/model media at all.
        guard args.count == (isMetadataBuild ? 4 : 3) else { throw Failure.invalidArtifact }
        metadata = isMetadataBuild
        let kernel = URL(fileURLWithPath: args[1])
        let root = URL(fileURLWithPath: args[2])
        let kernelFile = try pin(kernel, SHA256(), "7ec1873712c3254106416610efe0caeff959956b51e9cdb70fc9d0abbda4b266")
        let rootFile = try pin(root, SHA512(), "e09f2d9ff467b4e7ab21cf8b12efbc8a4a63686a2643e9d9ef0cab53c8c2b30947e7de6127606222853841762c25dfba094ec09f678d65c6064fe5dc483495ae")
        let config = VZVirtualMachineConfiguration()
        let loader = VZLinuxBootLoader(kernelURL: URL(fileURLWithPath: "/dev/fd/\(kernelFile.fileDescriptor)"))
        loader.commandLine = "console=hvc0 root=PARTUUID=dd9eb935-9519-4ce4-b336-06dcee35caf2 ro rootwait init=/bin/sh repopilot.qualification=1"
        config.bootLoader = loader
        if isMetadataBuild && (useRelay || isLoadQualification) {
            var pressure: Int32 = 0
            var length = MemoryLayout<Int32>.size
            guard ProcessInfo.processInfo.physicalMemory >= 16 << 30,
                  ProcessInfo.processInfo.activeProcessorCount >= 8,
                  sysctlbyname("kern.memorystatus_vm_pressure_level", &pressure, &length, nil, 0) == 0,
                  pressure == 1 else { throw Failure.invalidArtifact }
            config.cpuCount = 4
            config.memorySize = (isLoadQualification || modelCapableBuild ? 7 : 8) << 30
        } else {
            config.cpuCount = 2
            config.memorySize = 2 << 30
        }
        var devices = [VZStorageDeviceConfiguration]()
        var disks = [rootFile]
        if isMetadataBuild {
            let media = URL(fileURLWithPath: args[3])
            disks.append(try pin(media, SHA256(), metadataMediaDigest))
        }
        pins = [kernelFile] + disks
        for file in disks {
            let url = URL(fileURLWithPath: "/dev/fd/\(file.fileDescriptor)")
            let disk = try VZDiskImageStorageDeviceAttachment(url: url, readOnly: true, cachingMode: .uncached, synchronizationMode: .full)
            devices.append(VZVirtioBlockDeviceConfiguration(attachment: disk))
        }
        config.storageDevices = devices
        config.networkDevices = []
        config.directorySharingDevices = []
        config.socketDevices = useRelay ? [VZVirtioSocketDeviceConfiguration()] : []
        let serial = VZVirtioConsoleDeviceSerialPortConfiguration()
        consoleIn = Pipe()
        consoleOut = Pipe()
        serial.attachment = VZFileHandleSerialPortAttachment(fileHandleForReading: consoleIn.fileHandleForReading,
                                                             fileHandleForWriting: consoleOut.fileHandleForWriting)
        config.serialPorts = [serial]
        try config.validate()
        vm = VZVirtualMachine(configuration: config)
        super.init()
        vm.delegate = self
    }

    func stopFailed() {
        guard !finished else { return }
        log("guest_stop_failed sent=\(sent) connecting=\(connecting) complete=\(started)")
        finished = true
        if vm.canStop { vm.stop { _ in exit(1) } }
        DispatchQueue.main.asyncAfter(deadline: .now() + 3) { exit(1) }
    }

    func console(_ data: Data) {
        // Only bounded diagnostics. Never forward arbitrary serial data to the worker protocol.
        tail += String(decoding: data, as: UTF8.self)
        while let idx = tail.firstIndex(where: { $0.isNewline }) {
            let line = String(tail[..<idx]).trimmingCharacters(in: .whitespacesAndNewlines)
            tail.removeSubrange(...idx)
            if metadata && (line.contains("mount:") || line.contains("not found") || line.contains("error while") || line.contains("Permission denied") || line.contains("Invalid argument") || line.hasPrefix("Traceback") || line.contains("syntax error")) { log(String(line.prefix(240))) }
            if line.hasPrefix("RP_RESULT ") || line.hasPrefix("RP_ERROR ") { log(line) }
            if line.contains("Run /bin/sh as init process") && !sent {
                log("sending fixed bootstrap"); sent = true
                DispatchQueue.global().async {
                    self.consoleIn.fileHandleForWriting.write(Data(guestBootstrap.utf8))
                }
            }
            if line == "RP_GUEST_READY" && useRelay && !connecting {
                connecting = true
                connect()
            }
            if line == "RP_GUEST_COMPLETE" { started = true }
        }
        if tail.utf8.count > 16384 { log("console line limit"); stopFailed() }
    }

    func connect() {
        guard let socket = vm.socketDevices.first as? VZVirtioSocketDevice else { stopFailed(); return }
        socket.connect(toPort: 19093) { result in
            guard case .success(let connection) = result else { self.stopFailed(); return }
            DispatchQueue.global().async {
                do {
                    let guest = FileHandle(fileDescriptor: connection.fileDescriptor, closeOnDealloc: false)
                    let verifier: Curve25519.Signing.PublicKey?
                    let challenge: Data
                    if workerPublicKey.isEmpty {
                        verifier = nil; challenge = Data()
                    } else {
                        guard let key = Data(base64Encoded: workerPublicKey) else { throw Failure.invalidArtifact }
                        verifier = try Curve25519.Signing.PublicKey(rawRepresentation: key)
                        challenge = Curve25519.Signing.PrivateKey().publicKey.rawRepresentation
                        try FileHandle.standardOutput.write(contentsOf: challenge)
                    }
                    for step in 0..<4 {
                        let packet = try frame(STDIN_FILENO)
                        if step == 3, let verifier = verifier {
                            guard var fields = try JSONSerialization.jsonObject(with: packet.dropFirst(4)) as? [String: String],
                                  let identity = fields["identity"], identity.utf8.count == 64,
                                  let digest = fields["chat_digest"], digest.utf8.count == 64,
                                  let bodyText = fields["body"], let body = Data(base64Encoded: bodyText),
                                  SHA256.hash(data: body).map({ String(format: "%02x", $0) }).joined() == digest,
                                  let signatureText = fields.removeValue(forKey: "signature"),
                                  let signature = Data(base64Encoded: signatureText) else { throw Failure.invalidFrame }
                            let signed = Data("repopilot-guest-claimed-chat-v1\0".utf8) + challenge
                                + Data(identity.utf8) + Data(digest.utf8)
                            guard verifier.isValidSignature(signature, for: signed) else { throw Failure.invalidFrame }
                            let raw = try JSONSerialization.data(withJSONObject: fields)
                            var length = UInt32(raw.count).bigEndian
                            try guest.write(contentsOf: withUnsafeBytes(of: &length) { Data($0) } + raw)
                        } else {
                            try guest.write(contentsOf: packet)
                        }
                        try FileHandle.standardOutput.write(contentsOf: frame(connection.fileDescriptor))
                    }
                    connection.close()
                    DispatchQueue.main.async { self.relayComplete = true }
                } catch {
                    connection.close()
                    DispatchQueue.main.async { self.stopFailed() }
                }
            }
        }
    }

    func run() {
        consoleOut.fileHandleForReading.readabilityHandler = { handle in
            let data = handle.availableData
            if data.isEmpty { handle.readabilityHandler = nil; return }
            DispatchQueue.main.async { self.console(data) }
        }
        vm.start { result in
            log("virtualization start callback")
            if case .failure(let error) = result { log("VM start failed: \(error.localizedDescription)"); exit(1) }
        }
        if isLoadQualification || modelCapableBuild { checkPressure() }
        DispatchQueue.main.asyncAfter(deadline: .now() + (isLoadQualification ? 150 : 75)) { self.stopFailed() }
        RunLoop.main.run()
    }

    func checkPressure() {
        guard !finished else { return }
        var pressure: Int32 = 0
        var length = MemoryLayout<Int32>.size
        guard sysctlbyname("kern.memorystatus_vm_pressure_level", &pressure, &length, nil, 0) == 0,
              pressure == 1 else { log("host_pressure_stop level=\(pressure) errno=\(errno)"); stopFailed(); return }
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) { self.checkPressure() }
    }

    func guestDidStop(_ virtualMachine: VZVirtualMachine) {
        log("guestDidStop complete=\(started) relayComplete=\(relayComplete)")
        exit(!finished && started && (!useRelay || relayComplete) ? 0 : 1)
    }
    func virtualMachine(_ virtualMachine: VZVirtualMachine, didStopWithError error: Error) {
        log("VM failed: \(error.localizedDescription)")
        exit(1)
    }
}

@main enum Main {
    static func main() {
        signal(SIGPIPE, SIG_IGN)
        do { let runtime = try Runtime(arguments: CommandLine.arguments); withExtendedLifetime(runtime) { runtime.run() } }
        catch { log("Guest qualification failed: \(error)"); exit(1) }
    }
}
