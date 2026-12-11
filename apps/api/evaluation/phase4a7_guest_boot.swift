// Isolated, no-model Debian guest boot qualification. Not a report provider.
// Run only an ad-hoc-signed copy with com.apple.security.virtualization.
import CryptoKit
import Darwin
import Foundation
import AppKit
import Virtualization

private let expectedSize: UInt64 = 3_221_225_472
private let expectedSHA512 = "e09f2d9ff467b4e7ab21cf8b12efbc8a4a63686a2643e9d9ef0cab53c8c2b30947e7de6127606222853841762c25dfba094ec09f678d65c6064fe5dc483495ae"
private let kernelSHA256 = "0c9509f29ba6872423482954ef135db50f0e70ebdbbcaf4a81526590b18a1c45"
private let initrdSHA256 = "5444482da7a3debe491e108c51fcd7191b19005831d40fa7bdc29cb5c1407152"
// Project-owned console overlay: the verified Debian module and a fixed
// init-top load command appended to the original archive. Not vendor-signed.
private let consoleInitrdSHA256 = "d26b6773da08bd556b1b2359ab197eea4edd6a2140a9552d462f968d99907aa8"
private let markerInitrdSHA256 = "0608ef8bbbd3bc6738465f2145e16b7d1e9fc2acdb383d05acae3a526c3ba3d3"
private let maxSerialBytes = 2 * 1024 * 1024

private func fail(_ message: String) -> Never {
    fputs("guest_boot_error=\(message)\n", stderr)
    exit(1)
}

private func checkedBootFile(_ url: URL, expectedSize: off_t, expectedDigest: String) throws {
    var metadata = stat()
    guard lstat(url.path, &metadata) == 0, (metadata.st_mode & S_IFMT) == S_IFREG,
          metadata.st_uid == getuid(), metadata.st_size == expectedSize else {
        throw NSError(domain: "GuestBootFile", code: 1)
    }
    let fd = open(url.path, O_RDONLY | O_NOFOLLOW)
    guard fd >= 0 else { throw NSError(domain: NSPOSIXErrorDomain, code: Int(errno)) }
    let handle = FileHandle(fileDescriptor: fd, closeOnDealloc: true)
    var opened = stat()
    guard fstat(fd, &opened) == 0, opened.st_dev == metadata.st_dev,
          opened.st_ino == metadata.st_ino, opened.st_size == metadata.st_size else {
        throw NSError(domain: "GuestBootFile", code: 2)
    }
    var hash = SHA256()
    while let data = try handle.read(upToCount: 4 * 1024 * 1024), !data.isEmpty { hash.update(data: data) }
    let actual = hash.finalize().map { String(format: "%02x", $0) }.joined()
    guard actual == expectedDigest, fstat(fd, &opened) == 0,
          opened.st_size == metadata.st_size, opened.st_mtimespec.tv_sec == metadata.st_mtimespec.tv_sec,
          opened.st_mtimespec.tv_nsec == metadata.st_mtimespec.tv_nsec else {
        throw NSError(domain: "GuestBootFile", code: 3)
    }
}

private func checkedImage(_ url: URL) throws {
    var metadata = stat()
    guard lstat(url.path, &metadata) == 0, (metadata.st_mode & S_IFMT) == S_IFREG,
          metadata.st_uid == getuid(), UInt64(metadata.st_size) == expectedSize else {
        throw NSError(domain: "GuestImage", code: 1)
    }
    let fd = open(url.path, O_RDONLY | O_NOFOLLOW)
    guard fd >= 0 else { throw NSError(domain: NSPOSIXErrorDomain, code: Int(errno)) }
    let handle = FileHandle(fileDescriptor: fd, closeOnDealloc: true)
    var opened = stat()
    guard fstat(fd, &opened) == 0, opened.st_dev == metadata.st_dev,
          opened.st_ino == metadata.st_ino, opened.st_size == metadata.st_size else {
        throw NSError(domain: "GuestImage", code: 2)
    }
    var hash = SHA512()
    while let data = try handle.read(upToCount: 4 * 1024 * 1024), !data.isEmpty {
        hash.update(data: data)
    }
    let actual = hash.finalize().map { String(format: "%02x", $0) }.joined()
    guard actual == expectedSHA512, fstat(fd, &opened) == 0,
          opened.st_size == metadata.st_size, opened.st_mtimespec.tv_sec == metadata.st_mtimespec.tv_sec,
          opened.st_mtimespec.tv_nsec == metadata.st_mtimespec.tv_nsec else {
        throw NSError(domain: "GuestImage", code: 3)
    }
}

private final class FixedListener: NSObject, VZVirtioSocketListenerDelegate {
    private let lock = NSLock()
    private var accepted = false

    func listener(_ listener: VZVirtioSocketListener,
                  shouldAcceptNewConnection connection: VZVirtioSocketConnection,
                  from socketDevice: VZVirtioSocketDevice) -> Bool {
        lock.lock()
        let allow = !accepted
        accepted = true
        lock.unlock()
        guard allow else { return false }
        DispatchQueue.global().async {
            defer { connection.close() }
            var timeout = timeval(tv_sec: 2, tv_usec: 0)
            setsockopt(connection.fileDescriptor, SOL_SOCKET, SO_RCVTIMEO, &timeout,
                       socklen_t(MemoryLayout<timeval>.size))
            var bytes = [UInt8](repeating: 0, count: 64)
            let count = read(connection.fileDescriptor, &bytes, bytes.count)
            guard count == 6, Array(bytes.prefix(count)) == Array("HELLO\n".utf8) else {
                print("virtio_fixture_request=rejected")
                return
            }
            let reply = Array("CONTROLLED\n".utf8)
            let written = reply.withUnsafeBytes { write(connection.fileDescriptor, $0.baseAddress, $0.count) }
            print("virtio_fixture_reply=\(written == reply.count ? "sent" : "failed")")
        }
        return true
    }
}

private final class Supervisor: NSObject, VZVirtualMachineDelegate {
    let vm: VZVirtualMachine
    let listener = VZVirtioSocketListener()
    let fixture = FixedListener()
    let log: FileHandle
    let output = Pipe()
    let input = Pipe()
    let controlledGuestProbe: Bool
    let graphicsEnabled: Bool
    let workspace: URL
    var window: NSWindow?
    var display: VZVirtualMachineView?
    var readSource: DispatchSourceRead?
    var pressure: DispatchSourceMemoryPressure?
    var socketDevice: VZVirtioSocketDevice?
    var observed = Data()
    var stopping = false
    var finished = false
    var probeSent = false
    var loginObserved = false
    var hostProbeStarted = false
    var hostProbeFinished = false
    var hostProbeSuccess = false
    var guestProbeFinished = false
    var guestProbeSuccess = false
    var stopCode: Int32 = 1

    init(config: VZVirtualMachineConfiguration, serial: VZVirtioConsoleDeviceSerialPortConfiguration,
         log: FileHandle, controlledGuestProbe: Bool, graphicsEnabled: Bool, workspace: URL) {
        self.log = log
        self.controlledGuestProbe = controlledGuestProbe
        self.graphicsEnabled = graphicsEnabled
        self.workspace = workspace
        serial.attachment = VZFileHandleSerialPortAttachment(fileHandleForReading: input.fileHandleForReading,
                                                               fileHandleForWriting: output.fileHandleForWriting)
        self.vm = VZVirtualMachine(configuration: config, queue: DispatchQueue.main)
        super.init()
        vm.delegate = self
    }

    func start() {
        if graphicsEnabled {
            let app = NSApplication.shared
            app.setActivationPolicy(.accessory)
            let frame = NSRect(x: 0, y: 0, width: 1024, height: 768)
            let view = VZVirtualMachineView(frame: frame)
            view.virtualMachine = vm
            let guestWindow = NSWindow(contentRect: frame, styleMask: [.titled], backing: .buffered, defer: false)
            guestWindow.title = "RepoPilot isolated guest diagnostic"
            guestWindow.contentView = view
            guestWindow.orderFront(nil)
            display = view
            window = guestWindow
        }
        let source = DispatchSource.makeReadSource(fileDescriptor: output.fileHandleForReading.fileDescriptor,
                                                   queue: DispatchQueue.main)
        source.setEventHandler { [weak self] in self?.readSerial() }
        readSource = source
        source.resume()
        let mem = DispatchSource.makeMemoryPressureSource(eventMask: [.warning, .critical], queue: DispatchQueue.main)
        mem.setEventHandler { [weak self] in self?.stop(reason: "host_memory_pressure") }
        pressure = mem
        mem.resume()
        vm.start { [weak self] result in
            guard let self else { return }
            switch result {
            case .failure(let error):
                print("vm_start=failed error=\((error as NSError).domain):\((error as NSError).code)")
                self.finish(code: 1)
            case .success:
                print("vm_start=passed network_devices=0 cpu=2 memory_gib=4 model_attached=false")
                if self.graphicsEnabled {
                    DispatchQueue.main.asyncAfter(deadline: .now() + 30) { [weak self] in self?.captureDisplay() }
                }
                if let device = self.vm.socketDevices.first as? VZVirtioSocketDevice {
                    self.socketDevice = device
                    self.listener.delegate = self.fixture
                    device.setSocketListener(self.listener, forPort: 19091)
                    print("virtio_listener=registered port=19091 exchange=unverified")
                }
            }
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 120) { [weak self] in self?.stop(reason: "boot_watchdog") }
    }

    private func captureDisplay() {
        guard let view = display, let bitmap = view.bitmapImageRepForCachingDisplay(in: view.bounds) else {
            print("guest_display_capture=unavailable")
            return
        }
        view.cacheDisplay(in: view.bounds, to: bitmap)
        guard let png = bitmap.representation(using: .png, properties: [:]) else {
            print("guest_display_capture=unavailable")
            return
        }
        do {
            try png.write(to: workspace.appendingPathComponent("guest-display.png"), options: .withoutOverwriting)
            print("guest_display_capture=written")
        } catch { print("guest_display_capture=failed") }
    }

    private func readSerial() {
        let bytes = output.fileHandleForReading.availableData
        guard !bytes.isEmpty else { readSource?.cancel(); return }
        guard observed.count + bytes.count <= maxSerialBytes else { stop(reason: "serial_limit"); return }
        log.write(bytes)
        observed.append(bytes)
        let text = String(decoding: observed, as: UTF8.self)
        if text.contains("RP_VSOCK_REPLY=b'CONTROLLED\\n'") { guestProbeSuccess = true }
        if controlledGuestProbe && !probeSent && text.range(of: #"(?m)^root@[^\r\n]*[#$] ?$"#,
                options: .regularExpression) != nil {
            probeSent = true
            // Fixed, project-owned guest command only: enumerate interface names
            // and perform a single no-model virtio exchange with the fixed listener.
            let command = "printf 'RP_PROBE_START\\n'; ls /sys/class/net; python3 -u -c 'import socket; s=socket.socket(socket.AF_VSOCK,socket.SOCK_STREAM); s.bind((socket.VMADDR_CID_ANY,19092)); s.listen(1); s.settimeout(10); print(\"RP_GUEST_LISTENER_READY\",flush=True); c=socket.socket(socket.AF_VSOCK,socket.SOCK_STREAM); c.settimeout(5); c.connect((2,19091)); c.sendall(bytes([72,69,76,76,79,10])); print(\"RP_VSOCK_REPLY=\"+repr(c.recv(32)),flush=True); c.close(); a,_=s.accept(); q=a.recv(64); a.sendall(b\"CONTROLLED\\n\" if q==b\"HELLO\\n\" else b\"REJECT\\n\"); a.close(); s.close()'; printf '\\nRP_PROBE_END\\n'\n"
            input.fileHandleForWriting.write(Data(command.utf8))
            print("controlled_guest_probe=sent")
        } else if controlledGuestProbe && probeSent && !hostProbeStarted &&
                    text.range(of: #"(?m)^RP_GUEST_LISTENER_READY\r?$"#, options: .regularExpression) != nil {
            hostProbeStarted = true
            connectToControlledGuest()
        } else if controlledGuestProbe && probeSent && !guestProbeFinished &&
                    text.range(of: #"(?m)^RP_PROBE_END\r?$"#, options: .regularExpression) != nil {
            guestProbeFinished = true
            print("controlled_guest_probe=finished")
            if !hostProbeStarted || hostProbeFinished { stop(reason: hostProbeSuccess && guestProbeSuccess ? "controlled_probe_finished" : "controlled_probe_failed") }
        } else if !probeSent && !loginObserved && text.localizedCaseInsensitiveContains("login:") {
            loginObserved = true
            print("guest_login_prompt=observed")
            if !controlledGuestProbe { stop(reason: "login_prompt") }
        } else if !controlledGuestProbe && text.range(of: #"(?m)^root@[^\r\n]*[#$] ?$"#,
                    options: .regularExpression) != nil {
            print("guest_root_prompt=observed")
            stop(reason: "root_prompt")
        }
    }

    private func connectToControlledGuest() {
        guard let device = socketDevice else { hostProbeFinished = true; return }
        device.connect(toPort: 19092) { [weak self] result in
            switch result {
            case .failure:
                print("virtio_host_to_guest=connect_failed")
                self?.hostProbeFinished = true
                if self?.guestProbeFinished == true { self?.stop(reason: "controlled_probe_failed") }
            case .success(let connection):
                DispatchQueue.global().async { [weak self] in
                    defer { connection.close() }
                    var timeout = timeval(tv_sec: 3, tv_usec: 0)
                    setsockopt(connection.fileDescriptor, SOL_SOCKET, SO_RCVTIMEO, &timeout,
                               socklen_t(MemoryLayout<timeval>.size))
                    let hello = Array("HELLO\n".utf8)
                    let sent = hello.withUnsafeBytes { write(connection.fileDescriptor, $0.baseAddress, $0.count) }
                    var bytes = [UInt8](repeating: 0, count: 64)
                    let received = read(connection.fileDescriptor, &bytes, bytes.count)
                    let valid = sent == hello.count && received == 11 &&
                                Array(bytes.prefix(max(0, received))) == Array("CONTROLLED\n".utf8)
                    print("virtio_host_to_guest=\(valid ? "controlled_reply" : "failed")")
                    DispatchQueue.main.async {
                        self?.hostProbeFinished = true
                        self?.hostProbeSuccess = valid
                        if self?.guestProbeFinished == true {
                            self?.stop(reason: valid && self?.guestProbeSuccess == true ? "controlled_probe_finished" : "controlled_probe_failed")
                        }
                    }
                }
            }
        }
    }

    private func stop(reason: String) {
        guard !stopping && !finished else { return }
        stopping = true
        stopCode = ["login_prompt", "root_prompt", "controlled_probe_finished"].contains(reason) ? 0 : 1
        print("vm_stop_requested=\(reason)")
        do { try vm.requestStop() } catch { forceStop() }
        DispatchQueue.main.asyncAfter(deadline: .now() + 10) { [weak self] in self?.forceStop() }
    }

    private func forceStop() {
        guard !finished else { return }
        vm.stop { [weak self] error in
            if let error { print("vm_force_stop_error=\((error as NSError).domain):\((error as NSError).code)") }
            self?.finish(code: error == nil ? (self?.stopCode ?? 1) : 1)
        }
    }

    func guestDidStop(_ virtualMachine: VZVirtualMachine) { print("vm_stopped=guest"); finish(code: stopping ? stopCode : 1) }
    func virtualMachine(_ virtualMachine: VZVirtualMachine, didStopWithError error: Error) {
        print("vm_stopped=error domain=\((error as NSError).domain) code=\((error as NSError).code)")
        finish(code: 1)
    }

    private func finish(code: Int32) {
        guard !finished else { return }
        finished = true
        readSource?.cancel()
        pressure?.cancel()
        try? log.synchronize()
        print("qualification_exit=\(code)")
        exit(code)
    }
}

let flags = Array(CommandLine.arguments.dropFirst(5))
guard CommandLine.arguments.count >= 5, Set(flags).count == flags.count,
      flags.allSatisfy({ ["--controlled-guest-probe", "--graphics", "--derived-console-initrd", "--initrd-marker"].contains($0) }),
      !(flags.contains("--derived-console-initrd") && flags.contains("--initrd-marker")) else {
    fail("usage: supervisor verified-image new-workspace verified-kernel initrd [--controlled-guest-probe] [--graphics] [--derived-console-initrd | --initrd-marker]")
}
let controlledGuestProbe = flags.contains("--controlled-guest-probe")
let graphicsEnabled = flags.contains("--graphics")
let derivedConsoleInitrd = flags.contains("--derived-console-initrd")
let initrdMarker = flags.contains("--initrd-marker")
let chosenInitrdSize: off_t = initrdMarker ? 36_324_323 : derivedConsoleInitrd ? 36_324_154 : 30_006_708
let chosenInitrdSHA256 = initrdMarker ? markerInitrdSHA256 : derivedConsoleInitrd ? consoleInitrdSHA256 : initrdSHA256
let source = URL(fileURLWithPath: CommandLine.arguments[1])
let workspace = URL(fileURLWithPath: CommandLine.arguments[2], isDirectory: true)
let kernel = URL(fileURLWithPath: CommandLine.arguments[3])
let initrd = URL(fileURLWithPath: CommandLine.arguments[4])
guard source.path.hasPrefix("/"), workspace.path.hasPrefix("/"), VZVirtualMachine.isSupported else {
    fail("invalid_path_or_virtualization_unavailable")
}
var parentInfo = stat()
guard lstat(workspace.deletingLastPathComponent().path, &parentInfo) == 0,
      (parentInfo.st_mode & S_IFMT) == S_IFDIR, parentInfo.st_uid == getuid(),
      (parentInfo.st_mode & 0o022) == 0 else { fail("unsafe_workspace_parent") }
guard mkdir(workspace.path, mode_t(0o700)) == 0 else { fail("workspace_not_new") }
signal(SIGPIPE, SIG_IGN)
do {
    try checkedImage(source)
    let clone = workspace.appendingPathComponent("guest.raw")
    try FileManager.default.copyItem(at: source, to: clone)
    guard chmod(clone.path, mode_t(0o600)) == 0 else { fail("guest_copy_permissions") }
    try checkedImage(clone)
    print("verified_guest_copy_sha512=\(expectedSHA512) bytes=\(expectedSize)")
    try checkedBootFile(kernel, expectedSize: 32_956_352, expectedDigest: kernelSHA256)
    try checkedBootFile(initrd, expectedSize: chosenInitrdSize, expectedDigest: chosenInitrdSHA256)
    let kernelCopy = workspace.appendingPathComponent("vmlinuz")
    let initrdCopy = workspace.appendingPathComponent("initrd.img")
    try FileManager.default.copyItem(at: kernel, to: kernelCopy)
    try FileManager.default.copyItem(at: initrd, to: initrdCopy)
    guard chmod(kernelCopy.path, mode_t(0o600)) == 0,
          chmod(initrdCopy.path, mode_t(0o600)) == 0 else { fail("boot_copy_permissions") }
    try checkedBootFile(kernelCopy, expectedSize: 32_956_352, expectedDigest: kernelSHA256)
    try checkedBootFile(initrdCopy, expectedSize: chosenInitrdSize, expectedDigest: chosenInitrdSHA256)
    print("verified_guest_boot_files=passed")
    print("guest_initrd=\(initrdMarker ? "derived_marker_overlay" : derivedConsoleInitrd ? "derived_console_overlay" : "original_debian")")
    let loader = VZLinuxBootLoader(kernelURL: kernelCopy)
    loader.initialRamdiskURL = initrdCopy
    loader.commandLine = "console=hvc0 root=PARTUUID=dd9eb935-9519-4ce4-b336-06dcee35caf2 ro"
    let disk = try VZDiskImageStorageDeviceAttachment(url: clone, readOnly: false)
    let serial = VZVirtioConsoleDeviceSerialPortConfiguration()
    let config = VZVirtualMachineConfiguration()
    config.bootLoader = loader
    config.cpuCount = 2
    config.memorySize = 4 * 1024 * 1024 * 1024
    let primaryDisk = VZVirtioBlockDeviceConfiguration(attachment: disk)
    primaryDisk.blockDeviceIdentifier = "RP4A7GUEST"
    var disks: [VZStorageDeviceConfiguration] = [primaryDisk]
    if initrdMarker {
        let markerURL = workspace.appendingPathComponent("scratch-marker.raw")
        let markerFD = open(markerURL.path, O_CREAT | O_EXCL | O_RDWR | O_NOFOLLOW, mode_t(0o600))
        guard markerFD >= 0 else { fail("scratch_open_failed") }
        let resized = ftruncate(markerFD, 8 * 1024 * 1024)
        close(markerFD)
        guard resized == 0 else { fail("scratch_size_failed") }
        let markerDisk = try VZDiskImageStorageDeviceAttachment(url: markerURL, readOnly: false)
        let markerDevice = VZVirtioBlockDeviceConfiguration(attachment: markerDisk)
        markerDevice.blockDeviceIdentifier = "RP4A7SCRATCH"
        disks.append(markerDevice)
        print("scratch_marker=owned_8mib")
    }
    config.storageDevices = disks
    config.socketDevices = [VZVirtioSocketDeviceConfiguration()]
    config.serialPorts = [serial]
    config.networkDevices = []
    if graphicsEnabled {
        let graphics = VZVirtioGraphicsDeviceConfiguration()
        graphics.scanouts = [VZVirtioGraphicsScanoutConfiguration(widthInPixels: 1024, heightInPixels: 768)]
        config.graphicsDevices = [graphics]
    }
    let logPath = workspace.appendingPathComponent("serial.log").path
    let logFD = open(logPath, O_CREAT | O_EXCL | O_WRONLY | O_NOFOLLOW, mode_t(0o600))
    guard logFD >= 0 else { fail("serial_log_unavailable") }
    let log = FileHandle(fileDescriptor: logFD, closeOnDealloc: true)
    let supervisor = Supervisor(config: config, serial: serial, log: log, controlledGuestProbe: controlledGuestProbe,
                                graphicsEnabled: graphicsEnabled, workspace: workspace)
    try config.validate()
    print("config_validation=passed")
    supervisor.start()
    if graphicsEnabled { NSApplication.shared.run() } else { RunLoop.main.run() }
} catch {
    let error = error as NSError
    fail("setup_\(error.domain)_\(error.code)")
}
