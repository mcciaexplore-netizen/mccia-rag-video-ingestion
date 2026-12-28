"""IndicConformer 600M multilingual (AI4Bharat) for Hindi, Marathi and the other Indian languages.

The model is "gated" on Hugging Face: open https://huggingface.co/ai4bharat/indic-conformer-600m-multilingual while
logged in, accept the terms, then put your token in backend/.env as  HF_TOKEN=...  (never paste it in chat).
It has no English output: English speech goes to Whisper (see asr.py).

The weights come with Python code (model_onnx.py) that Hugging Face runs on your PC when the model is loaded
(trust_remote_code). That is the model authors' code; it only runs if you choose this model.

Settings (backend/.env):
    HF_TOKEN          your Hugging Face token (needed once to download)
    INDIC_DECODER     rnnt (default, more accurate in the first test) or ctc
    INDIC_MODEL       default ai4bharat/indic-conformer-600m-multilingual
    HF_HUB_CACHE      where Hugging Face keeps the 2.4 GB of model files (set it to a drive with space, e.g. D:/mccia-models/hf)
"""
import os

from dotenv import load_dotenv

MODEL_ID = "ai4bharat/indic-conformer-600m-multilingual"


class IndicASR:
    def __init__(self, models_dir):
        load_dotenv()
        token = os.getenv("HF_TOKEN") or os.getenv("HUGGINGFACE_HUB_TOKEN")
        if not token:
            raise RuntimeError("no HF_TOKEN in backend/.env (the model is gated on Hugging Face)")
        import torch
        from transformers import AutoModel
        self._torch = torch
        self.decoder = os.getenv("INDIC_DECODER", "rnnt").lower()
        self.model = AutoModel.from_pretrained(os.getenv("INDIC_MODEL", MODEL_ID), trust_remote_code=True,
                                               token=token)  # files go to HF_HUB_CACHE

    def transcribe(self, audio, lang):
        """audio: float32 numpy, mono, 16 kHz, a short piece (up to about 20 s). lang: 'hi', 'mr', ..."""
        wav = self._torch.from_numpy(audio).float().unsqueeze(0)
        with self._torch.no_grad():
            out = self.model(wav, lang, self.decoder)
        if isinstance(out, (list, tuple)):
            out = out[0]
        return str(out).strip()

    def close(self):
        self.model = None
