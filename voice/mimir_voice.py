"""Mimir's voice: NeuTTS on the Pi, without PyTorch.

The `neutts` package imports torch, transformers and librosa at module load,
close to a gigabyte on a Pi with 2GB free. Its runtime path is only this:
phonemise, generate speech tokens with llama.cpp, decode them with ONNX.
Encoding the reference clip needs torch, so that happens once on the PC and
arrives here as `ref_codes.npy` (see docs/PLAN_CLAUDE_VIA_MIMIR_2026-10-24.md).

The reference is a real actor's voice on Sony's character: private use only.
Never commit or publish the clip, the codes, or anything generated from them.

    python mimir_voice.py <backbone.gguf> <decoder.onnx> <ref_codes.npy> <ref.txt> "text" out.wav
"""

import re
import sys
import time
import unicodedata

import numpy as np
import onnxruntime as ort
import soundfile as sf
from llama_cpp import Llama

SAMPLE_RATE = 24_000
_QUOTES = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"'})


def _normalize(text: str) -> str:
    return unicodedata.normalize("NFKC", text.translate(_QUOTES))


class Voice:
    def __init__(self, backbone: str, decoder: str, ref_codes: str, ref_text: str) -> None:
        self.llm = Llama(model_path=backbone, n_ctx=2048, n_threads=4, verbose=False)
        self.decoder = ort.InferenceSession(decoder)
        self.ref_codes = "".join(f"<|speech_{i}|>" for i in np.load(ref_codes))
        self.ref_text = open(ref_text, encoding="utf-8").read().strip()
        fmt = self.llm.metadata.get("neuphonic.input_format")
        if fmt is None:  # same fallback neutts uses for older GGUFs
            template = self.llm.metadata.get("tokenizer.chat_template", "")
            bpe = "<|TEXT_PROMPT_START|>" in template and "Convert the text to speech" not in template
            fmt = "BPE" if bpe else "phonemes"
        self.phonemes = fmt == "phonemes"
        if self.phonemes:
            from phonemizer.backend import EspeakBackend

            self.g2p = EspeakBackend("en-us", preserve_punctuation=True, with_stress=True,
                                     words_mismatch="ignore", language_switch="remove-flags")

    def _phones(self, text: str) -> str:
        return " ".join(self.g2p.phonemize([text])[0].split())

    def _prompt(self, text: str) -> str:
        if self.phonemes:
            return ("user: Convert the text to speech:<|TEXT_PROMPT_START|>"
                    f"{self._phones(self.ref_text)} {self._phones(text)}<|TEXT_PROMPT_END|>\n"
                    f"assistant:<|SPEECH_GENERATION_START|>{self.ref_codes}")
        return (f"<|TEXT_PROMPT_START|>{_normalize(self.ref_text)} {_normalize(text)}"
                f"<|TEXT_PROMPT_END|><|SPEECH_GENERATION_START|>{self.ref_codes}")

    def say(self, text: str) -> np.ndarray:
        prompt = self._prompt(text)
        room = self.llm.n_ctx() - len(self.llm.tokenize(prompt.encode(), special=True))
        self.llm.reset()
        out = self.llm(prompt, max_tokens=room, temperature=1.0, top_k=50,
                       stop=["<|SPEECH_GENERATION_END|>"])["choices"][0]["text"]
        ids = [int(n) for n in re.findall(r"<\|speech_(\d+)\|>", out)]
        if not ids:
            raise ValueError("model produced no speech tokens")
        codes = np.array(ids, dtype=np.int32)[None, None, :]
        return self.decoder.run(None, {"codes": codes})[0][0, 0].astype(np.float32)


if __name__ == "__main__":
    backbone, decoder, codes, ref_txt, text, out = sys.argv[1:7]
    t0 = time.time()
    voice = Voice(backbone, decoder, codes, ref_txt)
    t1 = time.time()
    wav = voice.say(text)
    t2 = time.time()
    sf.write(out, wav, SAMPLE_RATE)
    secs = len(wav) / SAMPLE_RATE
    print(f"load {t1 - t0:.1f}s  generate {t2 - t1:.1f}s  audio {secs:.1f}s  "
          f"realtime x{secs / (t2 - t1):.2f}")
