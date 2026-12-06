// Validation-only driver for the pinned MiniCPM-o llama.cpp ARM64 source.
#include "common.h"
#include "ggml.h"
#include "llama.h"
#include "omni.h"
#include "sampling.h"

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cmath>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <sstream>
#include <stdexcept>
#include <thread>
#include <utility>
#include <vector>

namespace fs = std::filesystem;
using Clock = std::chrono::steady_clock;

static int64_t now_us() {
    return std::chrono::duration_cast<std::chrono::microseconds>(Clock::now().time_since_epoch()).count();
}

struct Turn {
    std::string id, speech, image;
};

static std::vector<Turn> read_turns(const fs::path &manifest) {
    std::ifstream input(manifest);
    std::vector<Turn> turns;
    for (std::string row; std::getline(input, row);) {
        size_t first = row.find('\t');
        size_t second = first == std::string::npos ? first : row.find('\t', first + 1);
        if (second == std::string::npos || first == 0 || second == first + 1) {
            throw std::runtime_error("Malformed comparison manifest");
        }
        turns.push_back({row.substr(0, first), row.substr(first + 1, second - first - 1), row.substr(second + 1)});
    }
    if (!input.eof() || turns.empty()) {
        throw std::runtime_error("Cannot read comparison manifest");
    }
    for (const auto &turn : turns) {
        if (turn.id.find_first_not_of("abcdefghijklmnopqrstuvwxyz0123456789-") != std::string::npos ||
            !fs::is_regular_file(turn.speech) || (!turn.image.empty() && !fs::is_regular_file(turn.image))) {
            throw std::runtime_error("Invalid manifest input: " + turn.id);
        }
    }
    return turns;
}

static std::string round_folder(size_t round) {
    std::ostringstream path;
    path << "round_" << std::setw(3) << std::setfill('0') << round;
    return path.str();
}

static void reset_turn(struct omni_context *ctx) {
    // Workers from the previous turn are already joined. Keep loaded weights and
    // vocoder conditioning, while removing prior LLM tokens and sampler history.
    llama_memory_clear(llama_get_memory(ctx->ctx_llama), /*data=*/false);
    common_sampler_reset(ctx->ctx_sampler);
    sliding_window_reset(ctx);
    ctx->n_past = 0;
    ctx->n_keep = 0;
    ctx->system_prompt_initialized = false;
    ctx->need_speek = false;
    ctx->speek_done = true;
}

int main(int argc, char **argv) {
    const bool followup = argc == 9 && std::string(argv[8]) == "--followup";
    if (argc != 8 && !followup) {
        std::cerr << "Usage: llama-omni-yijian-compare WEIGHTS REF_WAV TURNS_TSV OUTPUT CTX THREADS TURN_TIMEOUT_S [--followup]\n";
        return 2;
    }
    try {
        const fs::path weights(argv[1]), output(argv[4]);
        const auto turns = read_turns(argv[3]);
        if (followup && (turns.size() != 2 || turns[0].id != "followup-first" || turns[1].id != "followup-second" ||
                         !turns[0].image.empty() || !turns[1].image.empty())) {
            throw std::runtime_error("Follow-up requires the two audio-only baseline cases in order");
        }
        const int timeout_s = std::stoi(argv[7]);
        const fs::path base = weights.parent_path();
        fs::create_directories(output / "native-audio");
        std::ofstream events(output / "events.tsv");
        if (!events) {
            throw std::runtime_error("Cannot open comparison event file");
        }
        common_params params;
        params.model.path = weights.string();
        params.vpm_model = (base / "vision/MiniCPM-o-4_5-vision-F16.gguf").string();
        params.apm_model = (base / "audio/MiniCPM-o-4_5-audio-F16.gguf").string();
        params.tts_model = (base / "tts/MiniCPM-o-4_5-tts-F16.gguf").string();
        params.n_ctx = std::stoi(argv[5]);
        params.n_gpu_layers = 0;
        params.n_predict = 96;
        params.cpuparams.n_threads = std::stoi(argv[6]);
        params.cpuparams_batch.n_threads = params.cpuparams.n_threads;
        params.sampling.seed = 42;
        ggml_time_init();
        common_init();
        const auto load_start = now_us();
        auto *ctx = omni_init(&params, 2, true, (base / "tts").string(), 0, "cpu", false,
                              nullptr, nullptr, (output / "native-audio").string());
        if (!ctx) {
            throw std::runtime_error("omni_init failed");
        }
        events << "process\tloaded\t" << now_us() - load_start << std::endl;
        ctx->ref_audio_path = argv[2];

        std::atomic<int> valid_chunks{0};
        std::mutex followup_audio_mutex;
        decltype(ctx->audio_output_cb) followup_audio_callback;
        if (followup) {
            // Install once for this session. Swapping the small guarded handler
            // between turns keeps the native callback safe with live workers.
            ctx->audio_output_cb = [&](const float *samples, int count, int rate, bool final) {
                std::lock_guard<std::mutex> guard(followup_audio_mutex);
                if (followup_audio_callback) {
                    followup_audio_callback(samples, count, rate, final);
                }
            };
        }
        int previous_context = 0;
        llama_pos previous_last_position = -1;
        int result = 0;
        for (size_t round = 0; round < turns.size(); ++round) {
            const auto &turn = turns[round];
            const bool continuing = followup && round == 1;
            const bool keep_workers = followup && round == 0;
            events << turn.id << "\tpreparing\t" << round << std::endl;
            if (round && !continuing) {
                reset_turn(ctx);
            }
            valid_chunks.store(0);
            ctx->async = true;
            if (continuing) {
                const auto last_position = llama_memory_seq_pos_max(llama_get_memory(ctx->ctx_llama), 0);
                if (!ctx->system_prompt_initialized || !ctx->llm_thread.joinable() ||
                    ctx->n_past <= ctx->n_keep || ctx->n_past != previous_context || last_position < 0 ||
                    last_position != previous_last_position || ctx->simplex_round_idx != static_cast<int>(round)) {
                    events << turn.id << "\tfailed\tcontext_not_preserved" << std::endl;
                    result = 1;
                    break;
                }
                // Simplex decode already closed the assistant message and
                // appended the user prefix. Do not repeat system prefill.
                events << turn.id << "\tcontext_kept\t" << ctx->n_past << '\t' << last_position << std::endl;
            } else {
                ctx->simplex_round_idx = static_cast<int>(round);
                ctx->wav_turn_base = static_cast<int>(round * 1000);
                const auto system_start = now_us();
                if (!stream_prefill(ctx, "", "", 0) || !ctx->llm_thread.joinable()) {
                    events << turn.id << "\tfailed\tsystem_prefill" << std::endl;
                    result = 1;
                    break;
                }
                events << turn.id << "\tsystem_prefill\t" << now_us() - system_start << std::endl;
            }

            // The complete input file is available at this timestamp. Prefill
            // stays synchronous so the second timestamp is after real encoding/KV writes.
            ctx->async = false;
            const auto input_end = now_us();
            events << turn.id << "\tinput_ready\t" << input_end << std::endl;
            const int context_before = ctx->n_past;
            bool prefilled = stream_prefill(ctx, turn.speech, turn.image, 1);
            const auto prefill_end = now_us();
            if (!prefilled || ctx->n_past <= context_before) {
                events << turn.id << "\tfailed\tinput_prefill" << std::endl;
                result = 1;
                break;
            }
            events << turn.id << "\tinput_prefill\t" << prefill_end - input_end << '\t'
                   << ctx->n_past - context_before << std::endl;
            auto capture_audio = [&, input_end, prefill_end, pcm_path = output / (turn.id + ".first-pcm.tsv")]
                                 (const float *samples, int count, int rate, bool) {
                // The native writer clips these samples then casts to PCM16.
                // Zero-only chunks are skipped to avoid passing a silence flush.
                if (rate != 24000 || count <= 0 || !std::all_of(samples, samples + count, [](float sample) {
                        return std::isfinite(sample);
                    }) || !std::any_of(samples, samples + count, [](float sample) {
                        return std::abs(sample) >= 1.0f / 32767.0f;
                    })) {
                    return;
                }
                if (valid_chunks.fetch_add(1) == 0) {
                    const auto first = now_us();
                    std::ofstream pcm(pcm_path);
                    pcm << first - input_end << '\t' << first - prefill_end << '\t' << count << '\n';
                }
            };
            if (followup) {
                std::lock_guard<std::mutex> guard(followup_audio_mutex);
                followup_audio_callback = std::move(capture_audio);
            } else {
                ctx->audio_output_cb = std::move(capture_audio);
            }
            ctx->async = true;
            if (!stream_decode(ctx, output.string(), static_cast<int>(round))) {
                events << turn.id << "\tfailed\tdecode" << std::endl;
                result = 1;
                break;
            }
            events << turn.id << "\tdecoded\t" << now_us() - input_end << std::endl;
            {
                std::ofstream reply(output / (turn.id + ".txt"));
                std::lock_guard<std::mutex> guard(ctx->text_mtx);
                for (const auto &text : ctx->text_queue) {
                    if (text != "__END_OF_TURN__" && text != "__IS_LISTEN__") {
                        reply << text;
                    }
                }
            }

            const fs::path done = output / "native-audio" / round_folder(round) / "tts_wav/generation_done.flag";
            const auto limit = Clock::now() + std::chrono::seconds(timeout_s);
            while (!fs::is_regular_file(done) && Clock::now() < limit) {
                std::this_thread::sleep_for(std::chrono::milliseconds(30));
            }
            const bool finished = fs::is_regular_file(done);
            if (finished && keep_workers) {
                // The pinned token2wav worker creates the next round directory
                // after the completion flag, resetting its WAV index first.
                const auto next_wav_dir = output / "native-audio" / round_folder(round + 1) / "tts_wav";
                while ((!fs::is_directory(next_wav_dir) || !omni_tts_queues_empty(ctx)) && Clock::now() < limit) {
                    std::this_thread::sleep_for(std::chrono::milliseconds(30));
                }
                if (!fs::is_directory(next_wav_dir) || !omni_tts_queues_empty(ctx)) {
                    events << turn.id << "\tfailed\tnext_audio_round_not_ready" << std::endl;
                    result = 1;
                    break;
                }
                previous_context = ctx->n_past;
                previous_last_position = llama_memory_seq_pos_max(llama_get_memory(ctx->ctx_llama), 0);
                events << turn.id << "\tcontext_after\t" << previous_context << '\t' << previous_last_position << std::endl;
            } else {
                // A stopped or timed-out turn must not leak a callback into another.
                omni_prepare_for_reuse(ctx);
            }
            events << turn.id << "\tpcm_chunks\t" << valid_chunks.load() << std::endl;
            if (!finished) {
                events << turn.id << "\tfailed\taudio_completion" << std::endl;
                result = 1;
                break;
            }
            events << turn.id << "\tfinished\t" << now_us() - input_end << std::endl;
        }
        llama_perf_context_print(ctx->ctx_llama);
        omni_free(ctx);
        return result;
    } catch (const std::exception &error) {
        std::cerr << error.what() << '\n';
        return 2;
    }
}
