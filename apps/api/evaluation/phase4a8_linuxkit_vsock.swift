// No-network Linux boot and fixed, unauthenticated virtio-socket diagnostic.
// This is not an inference transport or a proof of supervisor identity.
import CryptoKit
import Darwin
import Foundation
import Virtualization

func event(_ message: String) { FileHandle.standardError.write(Data((message + "\n").utf8)) }

let imageSHA512 = "e09f2d9ff467b4e7ab21cf8b12efbc8a4a63686a2643e9d9ef0cab53c8c2b30947e7de6127606222853841762c25dfba094ec09f678d65c6064fe5dc483495ae"
let kernelSHA256 = "7ec1873712c3254106416610efe0caeff959956b51e9cdb70fc9d0abbda4b266"

func checkedFile(_ url: URL, size: off_t, sha: String, image: Bool = false) throws {
    var before = stat()
    guard lstat(url.path, &before) == 0, before.st_mode & S_IFMT == S_IFREG,
          before.st_uid == getuid(), before.st_size == size else {
        throw NSError(domain: "ReferenceArtifact", code: 1)
    }
    let fd = open(url.path, O_RDONLY | O_NOFOLLOW)
    guard fd >= 0 else { throw NSError(domain: NSPOSIXErrorDomain, code: Int(errno)) }
    let handle = FileHandle(fileDescriptor: fd, closeOnDealloc: true)
    var opened = stat()
    guard fstat(fd, &opened) == 0, before.st_dev == opened.st_dev,
          before.st_ino == opened.st_ino, before.st_size == opened.st_size else {
        throw NSError(domain: "ReferenceArtifact", code: 2)
    }
    var imageHash = SHA512()
    var fileHash = SHA256()
    while let data = try handle.read(upToCount: 4 * 1024 * 1024), !data.isEmpty {
        if image { imageHash.update(data: data) } else { fileHash.update(data: data) }
    }
    let actual: String
    if image { actual = imageHash.finalize().map { String(format: "%02x", $0) }.joined() }
    else { actual = fileHash.finalize().map { String(format: "%02x", $0) }.joined() }
    guard actual == sha, fstat(fd, &opened) == 0, opened.st_size == before.st_size,
          opened.st_mtimespec.tv_sec == before.st_mtimespec.tv_sec,
          opened.st_mtimespec.tv_nsec == before.st_mtimespec.tv_nsec else {
        throw NSError(domain: "ReferenceArtifact", code: 3)
    }
}

func readLine(_ fd: Int32) -> [UInt8]? {
    var bytes = [UInt8]()
    while bytes.count < 64 {
        var byte: UInt8 = 0
        let n = read(fd, &byte, 1)
        if n < 0 && errno == EINTR { continue }
        guard n == 1 else { return nil }
        bytes.append(byte)
        if byte == 10 { return bytes }
    }
    return nil
}

func writeAll(_ fd: Int32, _ bytes: [UInt8]) -> Bool {
    return bytes.withUnsafeBytes { raw in
        guard let base = raw.baseAddress else { return bytes.isEmpty }
        var offset = 0
        while offset < raw.count {
            let n = write(fd, base.advanced(by: offset), raw.count - offset)
            if n < 0 && errno == EINTR { continue }
            guard n > 0 else { return false }
            offset += n
        }
        return true
    }
}

final class Fixture: NSObject, VZVirtioSocketListenerDelegate {
    private let lock = NSLock()
    private var count = 0

    func listener(_ listener: VZVirtioSocketListener,
                  shouldAcceptNewConnection connection: VZVirtioSocketConnection,
                  from socketDevice: VZVirtioSocketDevice) -> Bool {
        lock.lock(); count += 1; let allow = count <= 2; lock.unlock()
        guard allow else { event("host_fixture=connection_limit"); return false }
        DispatchQueue.global().async {
            defer { connection.close() }
            let fd = connection.fileDescriptor
            var timeout = timeval(tv_sec: 5, tv_usec: 0)
            setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &timeout, socklen_t(MemoryLayout<timeval>.size))
            setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &timeout, socklen_t(MemoryLayout<timeval>.size))
            guard let request = readLine(fd) else { event("host_fixture=read_failed"); return }
            if request == Array("HELLO\n".utf8) {
                let ok = writeAll(fd, Array("CONTROLLED\n".utf8))
                event("host_fixture_valid=\(ok ? "responded" : "write_failed")")
            } else {
                let ok = writeAll(fd, Array("REJECT\n".utf8))
                event("host_fixture_invalid=\(ok ? "rejected" : "write_failed")")
            }
        }
        return true
    }
}

final class Delegate: NSObject, VZVirtualMachineDelegate {
    func guestDidStop(_ virtualMachine: VZVirtualMachine) { event("guest_shutdown=observed"); exit(0) }
    func virtualMachine(_ virtualMachine: VZVirtualMachine, didStopWithError error: Error) {
        event("guest_error=\((error as NSError).domain):\((error as NSError).code)"); exit(1)
    }
}

guard CommandLine.arguments.count == 4 else { event("usage: KERNEL IMAGE NEW_WORKSPACE"); exit(2) }
guard CommandLine.arguments.dropFirst().allSatisfy({ $0.hasPrefix("/") }) else {
    event("reference_error=absolute_paths_required"); exit(1)
}
let kernel = URL(fileURLWithPath: CommandLine.arguments[1])
let image = URL(fileURLWithPath: CommandLine.arguments[2])
let workspace = URL(fileURLWithPath: CommandLine.arguments[3], isDirectory: true)
var parent = stat()
guard lstat(workspace.deletingLastPathComponent().path, &parent) == 0,
      parent.st_mode & S_IFMT == S_IFDIR, parent.st_uid == getuid(),
      parent.st_mode & 0o022 == 0, mkdir(workspace.path, mode_t(0o700)) == 0 else {
    event("reference_error=workspace_parent_unsafe_or_workspace_exists"); exit(1)
}
signal(SIGPIPE, SIG_IGN)
do {
    try checkedFile(kernel, size: 39_135_240, sha: kernelSHA256)
    try checkedFile(image, size: 3_221_225_472, sha: imageSHA512, image: true)
    let kernelCopy = workspace.appendingPathComponent("kernel")
    let imageCopy = workspace.appendingPathComponent("guest.raw")
    for (source, target) in [(kernel, kernelCopy), (image, imageCopy)] {
        try FileManager.default.copyItem(at: source, to: target)
        guard chmod(target.path, mode_t(0o600)) == 0 else { event("reference_error=copy_permissions"); exit(1) }
    }
    try checkedFile(kernelCopy, size: 39_135_240, sha: kernelSHA256)
    try checkedFile(imageCopy, size: 3_221_225_472, sha: imageSHA512, image: true)
    event("artifact_identity=verified workspace=exclusive")
    let loader = VZLinuxBootLoader(kernelURL: kernelCopy)
    loader.commandLine = "console=hvc0 root=PARTUUID=dd9eb935-9519-4ce4-b336-06dcee35caf2 ro rootwait init=/bin/sh"
    let serial = VZVirtioConsoleDeviceSerialPortConfiguration()
    serial.attachment = VZFileHandleSerialPortAttachment(fileHandleForReading: FileHandle.standardInput,
                                                         fileHandleForWriting: FileHandle.standardOutput)
    let disk = try VZDiskImageStorageDeviceAttachment(url: imageCopy, readOnly: true)
    let config = VZVirtualMachineConfiguration()
    config.bootLoader = loader
    config.cpuCount = 2
    config.memorySize = 2 * 1024 * 1024 * 1024
    config.serialPorts = [serial]
    config.storageDevices = [VZVirtioBlockDeviceConfiguration(attachment: disk)]
    config.networkDevices = []
    config.socketDevices = [VZVirtioSocketDeviceConfiguration()]
    try config.validate()
    event("configuration=valid cpu=2 memory_mib=2048 network=none model=none disk=readonly")
    let vm = VZVirtualMachine(configuration: config)
    let delegate = Delegate()
    let fixture = Fixture()
    let listener = VZVirtioSocketListener()
    listener.delegate = fixture
    vm.delegate = delegate
    vm.start { result in
        switch result {
        case .success:
            guard let device = vm.socketDevices.first as? VZVirtioSocketDevice else {
                event("virtio_listener=unavailable"); exit(1)
            }
            device.setSocketListener(listener, forPort: 19091)
            event("framework_start_callback=success virtio_listener=registered")
            DispatchQueue.main.asyncAfter(deadline: .now() + 15) {
                device.connect(toPort: 19092) { result in
                    switch result {
                    case .failure(let error):
                        event("host_to_guest=connect_failed domain=\((error as NSError).domain) code=\((error as NSError).code)")
                    case .success(let connection):
                        DispatchQueue.global().async {
                            defer { connection.close() }
                            let fd = connection.fileDescriptor
                            var timeout = timeval(tv_sec: 5, tv_usec: 0)
                            setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &timeout, socklen_t(MemoryLayout<timeval>.size))
                            setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &timeout, socklen_t(MemoryLayout<timeval>.size))
                            guard writeAll(fd, Array("HELLO\n".utf8)),
                                  readLine(fd) == Array("CONTROLLED\n".utf8) else {
                                event("host_to_guest=exchange_failed"); return
                            }
                            var byte: UInt8 = 0
                            let closed = read(fd, &byte, 1) == 0
                            event("host_to_guest=\(closed ? "responded_and_closed" : "close_failed")")
                        }
                    }
                }
            }
        case .failure(let error):
            event("framework_start_callback=failed \((error as NSError).domain):\((error as NSError).code)"); exit(1)
        }
    }
    DispatchQueue.main.asyncAfter(deadline: .now() + 75) {
        event("watchdog=expired requesting_forced_stop")
        DispatchQueue.main.asyncAfter(deadline: .now() + 10) {
            event("forced_stop=callback_timeout"); exit(1)
        }
        vm.stop { error in
            if let error { event("forced_stop=failed \((error as NSError).code)"); exit(1) }
            event("forced_stop=success"); exit(1)
        }
    }
    withExtendedLifetime((delegate, fixture, listener)) { RunLoop.main.run() }
} catch {
    let failure = error as NSError
    event("setup_error=\(failure.domain):\(failure.code) description=\(failure.localizedDescription)")
    exit(1)
}
