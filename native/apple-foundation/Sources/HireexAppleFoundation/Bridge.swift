import Foundation
#if REQUIRE_APPLE_FOUNDATION && !canImport(FoundationModels)
#error("The native Apple build requires an SDK containing FoundationModels")
#endif
#if canImport(FoundationModels)
import FoundationModels
#endif

// One request per process keeps native model sessions isolated. Standard output
// is a single protocol record; neither prompts nor error descriptions are logged.
@main
struct HireexAppleFoundation {
    struct Message: Decodable {
        let role: String
        let content: String
    }

    struct Input: Decodable {
        let version: Int
        let messages: [Message]
        let temperature: Double
        let max_output_tokens: Int
        let json_object_mode: Bool
    }

    static func emit(_ fields: [String: Any]) {
        var payload = fields
        payload["version"] = 1
        guard let data = try? JSONSerialization.data(withJSONObject: payload, options: [.sortedKeys])
        else { return }
        FileHandle.standardOutput.write(data)
        FileHandle.standardOutput.write(Data([10]))
    }

    static func readInput() throws -> Input {
        var data = Data()
        while let chunk = try FileHandle.standardInput.read(upToCount: 65_536), !chunk.isEmpty {
            data.append(chunk)
            if data.count > 1_048_576 { throw InvalidInput() }
        }
        let input = try JSONDecoder().decode(Input.self, from: data)
        guard input.version == 1,
              !input.messages.isEmpty, input.messages.count <= 64,
              input.messages.contains(where: { $0.role != "system" }),
              input.messages.allSatisfy({
                  ["system", "user", "assistant"].contains($0.role)
                      && !$0.content.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
              }),
              input.temperature.isFinite, (0...1).contains(input.temperature),
              (1...8192).contains(input.max_output_tokens)
        else { throw InvalidInput() }
        return input
    }

    struct InvalidInput: Error {}

    static func main() async {
        let check = Array(CommandLine.arguments.dropFirst()) == ["--check"]
        guard CommandLine.arguments.count == 1 || check else {
            emit(["error": "invalid_request"])
            return
        }
        #if canImport(FoundationModels)
        if #available(macOS 26.0, *) {
            await run(check: check)
            return
        }
        #endif
        if check {
            emit(["available": false, "reason": "unsupported_platform"])
        } else {
            emit(["error": "unsupported_platform"])
        }
    }

    #if canImport(FoundationModels)
    @available(macOS 26.0, *)
    static func unavailableReason(_ model: SystemLanguageModel) -> String? {
        switch model.availability {
        case .available: return nil
        case .unavailable(.deviceNotEligible): return "device_not_eligible"
        case .unavailable(.appleIntelligenceNotEnabled): return "intelligence_disabled"
        case .unavailable(.modelNotReady): return "model_not_ready"
        case .unavailable: return "model_unavailable"
        @unknown default: return "model_unavailable"
        }
    }

    @available(macOS 26.0, *)
    static func run(check: Bool) async {
        let model = SystemLanguageModel.default
        if let reason = unavailableReason(model) {
            emit(check ? ["available": false, "reason": reason] : ["error": reason])
            return
        }
        if check {
            emit(["available": true])
            return
        }
        let input: Input
        do {
            input = try readInput()
        } catch {
            emit(["error": "invalid_request"])
            return
        }
        var instructions = input.messages.filter { $0.role == "system" }
            .map(\.content).joined(separator: "\n\n")
        if input.json_object_mode {
            instructions += "\nReturn exactly one valid JSON object without markdown or commentary."
        }
        let prompt = input.messages.filter { $0.role != "system" }
            .map { "\($0.role.uppercased()):\n\($0.content)" }.joined(separator: "\n\n")
        let session = LanguageModelSession(model: model, instructions: instructions)
        var options = GenerationOptions()
        options.temperature = input.temperature
        options.maximumResponseTokens = input.max_output_tokens
        do {
            let response = try await session.respond(to: prompt, options: options)
            let content = response.content.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !content.isEmpty else {
                emit(["error": "empty_response"])
                return
            }
            if input.json_object_mode {
                guard let bytes = content.data(using: .utf8),
                      let object = try? JSONSerialization.jsonObject(with: bytes),
                      object is [String: Any]
                else {
                    emit(["error": "invalid_json"])
                    return
                }
            }
            // macOS 26 does not report the stop reason. A response-token cap
            // can end plain text without throwing; do not invent a stop signal.
            // JSON requests above must still be complete parseable objects.
            emit(["content": content, "finish_reason": "unknown"])
        } catch let error as LanguageModelSession.GenerationError {
            switch error {
            case .exceededContextWindowSize:
                emit(["error": "context_size_exceeded"])
            case .assetsUnavailable:
                emit(["error": "model_not_ready"])
            case .guardrailViolation, .refusal:
                emit(["error": "refusal"])
            default:
                emit(["error": "generation_failed"])
            }
        } catch {
            // Error descriptions can contain request details. Only a stable
            // code crosses the native boundary, also for future SDK errors.
            emit(["error": "generation_failed"])
        }
    }
    #endif
}
