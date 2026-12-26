// kart64x-record: records the main display with ScreenCaptureKit, keeping only the windows and
// audio of the listed apps, into a .mov (HEVC or H.264 video, AAC audio).
//
//   kart64x-record --output <file.mov> [--bundle-id <id>]... [--app <path.app>]... [--codec hevc|h264]
//
// --app matches by bundle location, for apps whose Info.plist has no CFBundleIdentifier.
// Listed apps may start after the recorder; it adds them to the filter as they appear.
// SIGINT/SIGTERM: stop, finish the file, print "[record] SAVED <path> <seconds>".

import AppKit
import AVFoundation
import CoreMedia
import Foundation
import ScreenCaptureKit

setvbuf(stdout, nil, _IOLBF, 0)

func log(_ message: String) {
    print("[record] \(message)")
}

func fail(_ message: String, code: Int32 = 1) -> Never {
    FileHandle.standardError.write("[record] ERROR \(message)\n".data(using: .utf8)!)
    exit(code)
}

enum Codec: String {
    case hevc
    case h264
}

struct Options {
    let outputURL: URL
    let bundleIDs: Set<String>
    let appPaths: Set<String>
    let codec: Codec

    static func parse(_ arguments: [String]) -> Options {
        var output: String?
        var bundleIDs = Set<String>()
        var appPaths = Set<String>()
        var codec = Codec.hevc
        var iterator = arguments.makeIterator()
        while let flag = iterator.next() {
            guard let value = iterator.next() else { fail("missing value for \(flag)", code: 64) }
            switch flag {
            case "--output": output = value
            case "--bundle-id": bundleIDs.insert(value)
            case "--app": appPaths.insert(canonicalPath(value))
            case "--codec":
                guard let parsed = Codec(rawValue: value) else { fail("unknown codec \(value)", code: 64) }
                codec = parsed
            default: fail("unknown argument \(flag)", code: 64)
            }
        }
        guard let output else { fail("--output is required", code: 64) }
        guard !bundleIDs.isEmpty || !appPaths.isEmpty else { fail("give at least one --bundle-id or --app", code: 64) }
        let outputURL = URL(fileURLWithPath: output)
        return Options(outputURL: outputURL, bundleIDs: bundleIDs, appPaths: appPaths, codec: codec)
    }
}

func canonicalPath(_ path: String) -> String {
    URL(fileURLWithPath: path).resolvingSymlinksInPath().standardizedFileURL.path
}

func matches(_ app: SCRunningApplication, _ options: Options) -> Bool {
    if options.bundleIDs.contains(app.bundleIdentifier) {
        return true
    }
    guard !options.appPaths.isEmpty,
          let bundleURL = NSRunningApplication(processIdentifier: app.processID)?.bundleURL else {
        return false
    }
    let bundlePath = canonicalPath(bundleURL.path)
    return options.appPaths.contains(bundlePath)
}

let videoFrameRate: Int32 = 60
let hevcBitRate = 60_000_000
let h264BitRate = 80_000_000
let audioSampleRate = 48_000
let audioChannels = 2
let audioBitRate = 256_000
let appPollInterval: UInt64 = 250_000_000  // ns

final class Recorder: NSObject, SCStreamOutput, SCStreamDelegate, @unchecked Sendable {
    let options: Options
    let display: SCDisplay
    let pixelWidth: Int
    let pixelHeight: Int
    // One serial queue for both outputs, so the writer is only touched from here.
    let sampleQueue = DispatchQueue(label: "kart64x.record.samples")
    let writer: AVAssetWriter
    let videoInput: AVAssetWriterInput
    let audioInput: AVAssetWriterInput
    var stream: SCStream?
    var includedPIDs = Set<pid_t>()
    var sessionStart: CMTime?
    var finishing = false
    var videoFrames = 0
    var droppedFrames = 0
    var audioBuffers = 0
    var repeatedFrames = 0
    var lastFrame: CMSampleBuffer?

    init(options: Options, display: SCDisplay, pixelWidth: Int, pixelHeight: Int) throws {
        self.options = options
        self.display = display
        self.pixelWidth = pixelWidth
        self.pixelHeight = pixelHeight

        guard !FileManager.default.fileExists(atPath: options.outputURL.path) else {
            throw CocoaError(.fileWriteFileExists)
        }
        writer = try AVAssetWriter(outputURL: options.outputURL, fileType: .mov)

        let isHEVC = options.codec == .hevc
        let compression: [String: Any] = [
            AVVideoAverageBitRateKey: isHEVC ? hevcBitRate : h264BitRate,
            AVVideoExpectedSourceFrameRateKey: videoFrameRate,
            AVVideoMaxKeyFrameIntervalKey: Int(videoFrameRate) * 2,
            AVVideoProfileLevelKey: isHEVC
                ? kVTProfileLevel_HEVC_Main_AutoLevel as String
                : AVVideoProfileLevelH264HighAutoLevel,
        ]
        let colorProperties: [String: Any] = [
            AVVideoColorPrimariesKey: AVVideoColorPrimaries_ITU_R_709_2,
            AVVideoTransferFunctionKey: AVVideoTransferFunction_ITU_R_709_2,
            AVVideoYCbCrMatrixKey: AVVideoYCbCrMatrix_ITU_R_709_2,
        ]
        let videoSettings: [String: Any] = [
            AVVideoCodecKey: isHEVC ? AVVideoCodecType.hevc : AVVideoCodecType.h264,
            AVVideoWidthKey: pixelWidth,
            AVVideoHeightKey: pixelHeight,
            AVVideoCompressionPropertiesKey: compression,
            AVVideoColorPropertiesKey: colorProperties,
        ]
        videoInput = AVAssetWriterInput(mediaType: .video, outputSettings: videoSettings)
        videoInput.expectsMediaDataInRealTime = true

        let audioSettings: [String: Any] = [
            AVFormatIDKey: kAudioFormatMPEG4AAC,
            AVSampleRateKey: audioSampleRate,
            AVNumberOfChannelsKey: audioChannels,
            AVEncoderBitRateKey: audioBitRate,
        ]
        audioInput = AVAssetWriterInput(mediaType: .audio, outputSettings: audioSettings)
        audioInput.expectsMediaDataInRealTime = true

        guard writer.canAdd(videoInput), writer.canAdd(audioInput) else {
            throw NSError(domain: "kart64x", code: 1, userInfo: [NSLocalizedDescriptionKey: "AVAssetWriter rejected the inputs"])
        }
        writer.add(videoInput)
        writer.add(audioInput)
        super.init()
    }

    func makeFilter(_ apps: [SCRunningApplication]) -> SCContentFilter {
        // Application inclusion also scopes captured audio to these apps.
        let filter = SCContentFilter(display: display, including: apps, exceptingWindows: [])
        filter.includeMenuBar = false
        return filter
    }

    func matchingApps(_ content: SCShareableContent) -> [SCRunningApplication] {
        content.applications.filter { matches($0, options) }
    }

    func start(content: SCShareableContent) async throws {
        let configuration = SCStreamConfiguration()
        configuration.width = pixelWidth
        configuration.height = pixelHeight
        configuration.minimumFrameInterval = CMTime(value: 1, timescale: videoFrameRate)
        configuration.showsCursor = false
        configuration.pixelFormat = kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange
        configuration.colorSpaceName = CGColorSpace.sRGB
        configuration.colorMatrix = CGDisplayStream.yCbCrMatrix_ITU_R_709_2
        configuration.queueDepth = 8
        configuration.capturesAudio = true
        configuration.sampleRate = audioSampleRate
        configuration.channelCount = audioChannels
        configuration.excludesCurrentProcessAudio = true

        let apps = matchingApps(content)
        includedPIDs = Set(apps.map(\.processID))
        let stream = SCStream(filter: makeFilter(apps), configuration: configuration, delegate: self)
        try stream.addStreamOutput(self, type: .screen, sampleHandlerQueue: sampleQueue)
        try stream.addStreamOutput(self, type: .audio, sampleHandlerQueue: sampleQueue)
        guard writer.startWriting() else {
            throw writer.error ?? NSError(domain: "kart64x", code: 2, userInfo: [NSLocalizedDescriptionKey: "AVAssetWriter failed to start"])
        }
        try await stream.startCapture()
        self.stream = stream
        logApps(apps, prefix: "including")
    }

    func logApps(_ apps: [SCRunningApplication], prefix: String) {
        let names = apps.map { "\($0.applicationName)(\($0.processID))" }.joined(separator: " ")
        log("\(prefix): \(names.isEmpty ? "no listed app running yet" : names)")
    }

    // Listed apps may launch after capture starts; widen the filter when a new one appears.
    func pollApps() async {
        while !Task.isCancelled {
            try? await Task.sleep(nanoseconds: appPollInterval)
            guard let stream,
                  let content = try? await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: false) else {
                continue
            }
            let apps = matchingApps(content)
            let pids = Set(apps.map(\.processID))
            guard !pids.isSubset(of: includedPIDs) else { continue }
            do {
                try await stream.updateContentFilter(makeFilter(apps))
                includedPIDs = pids
                logApps(apps, prefix: "now including")
            } catch {
                log("filter update failed: \(error.localizedDescription)")
            }
        }
    }

    func stream(_ stream: SCStream, didOutputSampleBuffer sampleBuffer: CMSampleBuffer, of type: SCStreamOutputType) {
        guard !finishing, sampleBuffer.isValid else { return }
        switch type {
        case .screen: appendVideo(sampleBuffer)
        case .audio: appendAudio(sampleBuffer)
        default: break
        }
    }

    func frameStatus(_ sampleBuffer: CMSampleBuffer) -> SCFrameStatus? {
        let attachments = CMSampleBufferGetSampleAttachmentsArray(sampleBuffer, createIfNecessary: false)
            as? [[SCStreamFrameInfo: Any]]
        let rawStatus = attachments?.first?[.status] as? Int
        return rawStatus.flatMap(SCFrameStatus.init(rawValue:))
    }

    func appendVideo(_ sampleBuffer: CMSampleBuffer) {
        let status = frameStatus(sampleBuffer)
        let timestamp = sampleBuffer.presentationTimeStamp
        if status == .idle {
            repeatLastFrame(at: timestamp)
            return
        }
        guard status == .complete else { return }
        if sessionStart == nil {
            // Audio and video share the host clock, so one session start keeps them in sync.
            writer.startSession(atSourceTime: timestamp)
            sessionStart = timestamp
        }
        lastFrame = sampleBuffer
        writeFrame(sampleBuffer)
    }

    // An idle frame means the screen didn't change; repeating the last image keeps the
    // file at a steady frame rate instead of leaving a gap (e.g. while both games show black).
    func repeatLastFrame(at timestamp: CMTime) {
        guard let lastFrame, timestamp > lastFrame.presentationTimeStamp else { return }
        var timing = CMSampleTimingInfo(duration: .invalid, presentationTimeStamp: timestamp, decodeTimeStamp: .invalid)
        var repeated: CMSampleBuffer?
        let status = CMSampleBufferCreateCopyWithNewTiming(
            allocator: kCFAllocatorDefault, sampleBuffer: lastFrame,
            sampleTimingEntryCount: 1, sampleTimingArray: &timing, sampleBufferOut: &repeated)
        guard status == noErr, let repeated else { return }
        self.lastFrame = repeated
        if writeFrame(repeated) {
            repeatedFrames += 1
        }
    }

    @discardableResult
    func writeFrame(_ sampleBuffer: CMSampleBuffer) -> Bool {
        guard videoInput.isReadyForMoreMediaData, videoInput.append(sampleBuffer) else {
            droppedFrames += 1
            return false
        }
        videoFrames += 1
        return true
    }

    func appendAudio(_ sampleBuffer: CMSampleBuffer) {
        guard let sessionStart, sampleBuffer.presentationTimeStamp >= sessionStart else { return }
        guard audioInput.isReadyForMoreMediaData, audioInput.append(sampleBuffer) else { return }
        audioBuffers += 1
    }

    func stream(_ stream: SCStream, didStopWithError error: Error) {
        log("stream stopped: \(error.localizedDescription)")
        Task { await self.finish(exitCode: 1) }
    }

    var finishStarted = false

    @MainActor
    func finish(exitCode: Int32) async {
        guard !finishStarted else { return }
        finishStarted = true
        try? await stream?.stopCapture()

        let hasFrames: Bool = await withCheckedContinuation { continuation in
            sampleQueue.async {
                self.finishing = true
                continuation.resume(returning: self.sessionStart != nil)
            }
        }
        guard hasFrames else {
            writer.cancelWriting()
            fail("no video frames were captured; nothing saved")
        }
        videoInput.markAsFinished()
        audioInput.markAsFinished()
        await writer.finishWriting()
        guard writer.status == .completed else {
            fail("could not finish \(options.outputURL.path): \(writer.error?.localizedDescription ?? "unknown error")")
        }

        let asset = AVURLAsset(url: options.outputURL)
        let duration = (try? await asset.load(.duration)).map(CMTimeGetSeconds) ?? 0
        let seconds = String(format: "%.2f", duration)
        log("frames \(videoFrames) (repeated \(repeatedFrames)) dropped \(droppedFrames) audio-buffers \(audioBuffers)")
        log("SAVED \(options.outputURL.path) \(seconds)")
        exit(exitCode)
    }
}

let options = Options.parse(Array(CommandLine.arguments.dropFirst()))

// Signals are delivered as dispatch sources so the file can be finished cleanly.
signal(SIGINT, SIG_IGN)
signal(SIGTERM, SIG_IGN)
var recorder: Recorder?
var stopRequested = false
let signalSources = [SIGINT, SIGTERM].map { signalNumber in
    let source = DispatchSource.makeSignalSource(signal: signalNumber, queue: .main)
    source.setEventHandler {
        guard !stopRequested else { return }
        stopRequested = true
        guard let recorder else {
            log("stopped before capture started")
            exit(130)
        }
        Task { @MainActor in await recorder.finish(exitCode: 0) }
    }
    source.resume()
    return source
}

Task { @MainActor in
    let content: SCShareableContent
    do {
        content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: false)
    } catch {
        fail("""
            cannot list screen content (\(error.localizedDescription)).
            Grant Screen Recording to your terminal app in System Settings > Privacy & Security > \
            Screen & System Audio Recording, then restart the terminal.
            """, code: 2)
    }
    let mainDisplayID = CGMainDisplayID()
    guard let display = content.displays.first(where: { $0.displayID == mainDisplayID }) else {
        fail("main display not found in shareable content", code: 2)
    }
    let displayFilter = SCContentFilter(display: display, excludingWindows: [])
    let scale = CGFloat(SCShareableContent.info(for: displayFilter).pointPixelScale)
    let pixelWidth = Int(CGFloat(display.width) * scale)
    let pixelHeight = Int(CGFloat(display.height) * scale)

    do {
        let newRecorder = try Recorder(options: options, display: display, pixelWidth: pixelWidth, pixelHeight: pixelHeight)
        try await newRecorder.start(content: content)
        recorder = newRecorder
    } catch {
        fail("capture setup failed: \(error.localizedDescription)", code: 3)
    }
    guard let recorder else { return }
    log("CAPTURING \(pixelWidth)x\(pixelHeight) @\(videoFrameRate)fps \(options.codec.rawValue) -> \(options.outputURL.path)")
    await recorder.pollApps()
}

dispatchMain()
