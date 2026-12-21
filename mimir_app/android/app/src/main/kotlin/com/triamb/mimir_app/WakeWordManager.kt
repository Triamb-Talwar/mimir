package com.triamb.mimir_app

import android.content.Context
import android.content.Intent
import android.util.Log
import org.json.JSONObject
import org.vosk.Model
import org.vosk.Recognizer
import org.vosk.android.RecognitionListener
import org.vosk.android.SpeechService
import org.vosk.android.StorageService

/**
 * Native, always-on wake-word detector using Vosk (offline, free, no account).
 *
 * Runs entirely in Kotlin so it survives the Flutter isolate being torn down,
 * and streams the mic through a small keyword grammar. On hearing a wake word
 * it launches Mimir's voice chat via the same intent the Quick Settings tile
 * uses.
 *
 * Gated on [enabled] (persisted in SharedPreferences) so it never holds the
 * mic unless the user turned it on.
 */
object WakeWordManager {
    private const val TAG = "WakeWord"
    // Restrict recognition to the wake words plus the "unknown" token. This
    // keeps Vosk fast and accurate for spotting, not full transcription.
    // "mimir" is OUT OF VOCABULARY in vosk-model-small-en-us: the word is not in
    // the model's lexicon, so the recogniser can never emit it no matter how
    // clearly it is said. That is why the wake word has been "jarvis" on a thing
    // called Mimir.
    //
    // The workaround is phonetically-close proxies that ARE in the lexicon.
    // "Mimir" is said MEE-meer, so "mimi" and "me mere" land near it. Both were
    // picked for being unlikely to occur in ordinary speech — note that the
    // tempting "me more" was rejected precisely because "give me more time" is a
    // sentence Triamb is likely to say to Mimir about game time.
    //
    // "jarvis" stays so nothing regresses while the proxies are tuned on-device;
    // the recognised text is logged below, so watch logcat for what actually
    // fires and prune from there. The real fix is openWakeWord, which trains on
    // a custom word directly — that is on the Pi's roadmap once it has a mic.
    private const val GRAMMAR =
        "[\"mimir\", \"mimi\", \"me mere\", \"jarvis\", \"hey mimir\", \"ok mimir\", \"hey mimi\", \"[unk]\"]"
    private val WAKE_TOKENS = listOf("mimir", "mimi", "me mere", "jarvis")

    private var model: Model? = null
    private var speechService: SpeechService? = null
    @Volatile private var running = false
    private var lastFireAt = 0L

    fun isEnabledPref(context: Context): Boolean =
        context.getSharedPreferences("FlutterSharedPreferences", Context.MODE_PRIVATE)
            .getBoolean("flutter.wake_word_enabled", false)

    fun setEnabledPref(context: Context, enabled: Boolean) {
        context.getSharedPreferences("FlutterSharedPreferences", Context.MODE_PRIVATE)
            .edit().putBoolean("flutter.wake_word_enabled", enabled).apply()
    }

    fun start(context: Context) {
        if (running) return
        if (!isEnabledPref(context)) {
            Log.i(TAG, "not enabled; skipping")
            return
        }
        running = true
        // Unpack the bundled model to internal storage on first run, then load.
        // Catch Throwable (not just Exception): Vosk loads native code via JNA
        // which can throw UnsatisfiedLinkError — that must degrade gracefully,
        // never crash the whole app.
        try {
            StorageService.unpack(
                context, "vosk-model", "vosk",
                { unpacked ->
                    try {
                        model = unpacked
                        startRecognition(context.applicationContext)
                    } catch (t: Throwable) {
                        Log.e(TAG, "load failed: ${t.message}")
                        running = false
                    }
                },
                { exception ->
                    Log.e(TAG, "unpack failed: ${exception.message}")
                    running = false
                }
            )
        } catch (t: Throwable) {
            Log.e(TAG, "wake word init failed: ${t.message}")
            running = false
        }
    }

    private fun startRecognition(appContext: Context) {
        val m = model ?: return
        val recognizer = Recognizer(m, 16000.0f, GRAMMAR)
        val service = SpeechService(recognizer, 16000.0f)
        speechService = service
        service.startListening(object : RecognitionListener {
            override fun onPartialResult(hypothesis: String?) {
                checkForWake(appContext, hypothesis, partial = true)
            }

            override fun onResult(hypothesis: String?) {
                checkForWake(appContext, hypothesis, partial = false)
            }

            override fun onFinalResult(hypothesis: String?) {}
            override fun onError(exception: Exception?) {
                Log.e(TAG, "recognition error: ${exception?.message}")
            }

            override fun onTimeout() {}
        })
        Log.i(TAG, "listening for wake word")
    }

    private fun checkForWake(context: Context, hypothesis: String?, partial: Boolean) {
        if (hypothesis == null) return
        val text = try {
            val obj = JSONObject(hypothesis)
            (if (partial) obj.optString("partial") else obj.optString("text")).lowercase()
        } catch (_: Exception) {
            return
        }
        if (text.isBlank()) return
        if (WAKE_TOKENS.any { text.contains(it) }) {
            val now = System.currentTimeMillis()
            // Debounce: one wake per 3s so a lingering partial doesn't refire.
            if (now - lastFireAt < 3000) return
            lastFireAt = now
            Log.i(TAG, "WAKE detected in: '$text'")
            fireVoiceChat(context)
        }
    }

    private fun fireVoiceChat(context: Context) {
        try {
            val intent = Intent(context, MainActivity::class.java).apply {
                action = MainActivity.ACTION_VOICE_WAKE
                addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP)
                putExtra(MainActivity.EXTRA_VOICE_WAKE, true)
            }
            context.startActivity(intent)
        } catch (e: Exception) {
            Log.e(TAG, "launch failed: ${e.message}")
        }
    }

    /**
     * Fully release the mic so the chat's speech-to-text can use it. We stop
     * AND shut down the recognizer (not just pause) because a paused Vosk
     * SpeechService keeps the AudioRecord open, which starves speech_to_text.
     */
    fun pause() {
        try {
            speechService?.stop()
            speechService?.shutdown()
        } catch (_: Throwable) {}
        speechService = null
        Log.i(TAG, "paused (mic released)")
    }

    fun resume(context: Context) {
        // Re-create the recognizer from the (cached) model and start listening.
        val m = model
        if (!running || m == null) {
            start(context)
            return
        }
        try {
            startRecognition(context.applicationContext)
        } catch (t: Throwable) {
            Log.e(TAG, "resume failed: ${t.message}")
        }
    }

    fun stop() {
        running = false
        try {
            speechService?.stop()
            speechService?.shutdown()
        } catch (_: Exception) {}
        speechService = null
    }
}
