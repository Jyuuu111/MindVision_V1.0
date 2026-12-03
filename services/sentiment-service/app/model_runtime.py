from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any


class SentimentModelRuntime:
    """Local inference facade for migrated BettaFish sentiment models."""

    def __init__(self) -> None:
        self.root = Path(__file__).resolve().parent / "sentiment_model"
        self.backend = os.getenv("SENTIMENT_MODEL_BACKEND", "lexicon").lower()
        self.model_type = os.getenv("SENTIMENT_MODEL_TYPE", "bayes").lower()
        self.auto_download = os.getenv("SENTIMENT_MODEL_AUTO_DOWNLOAD", "false").lower() == "true"
        self.cache_dir = Path(os.getenv("SENTIMENT_MODEL_CACHE_DIR", str(self.root / "model_cache")))

    def inventory(self) -> dict[str, Any]:
        return {
            "backend": self.backend,
            "model_type": self.model_type,
            "auto_download": self.auto_download,
            "cache_dir": str(self.cache_dir),
            "available_backends": [
                "lexicon",
                "machine_learning",
                "multilingual_transformer",
                "qwen3",
            ],
            "migrated_model_dirs": [
                str(path.relative_to(self.root))
                for path in self.root.iterdir()
                if path.is_dir()
            ],
        }

    def analyze(self, text: str) -> dict[str, Any] | None:
        if self.backend in {"machine_learning", "ml"}:
            return self._machine_learning(text)
        if self.backend in {"multilingual", "multilingual_transformer", "transformer"}:
            return self._multilingual_transformer(text)
        if self.backend == "qwen3":
            return self._qwen3(text)
        return None

    def _machine_learning(self, text: str) -> dict[str, Any]:
        model_dir = self.root / "WeiboSentiment_MachineLearning"
        sys.path.insert(0, str(model_dir))
        try:
            from predict import SentimentPredictor  # type: ignore

            predictor = SentimentPredictor()
            model_files = {
                "bayes": "bayes_model.pkl",
                "svm": "svm_model.pkl",
                "xgboost": "xgboost_model.pkl",
                "lstm": "lstm_model.pth",
                "bert": "bert_model.pth",
            }
            model_file = model_files.get(self.model_type, f"{self.model_type}_model.pkl")
            predictor.load_model(self.model_type, str(model_dir / "model" / model_file))
            if not predictor.models:
                return self._unavailable("model_file_missing", f"{self.model_type} model was not loaded")
            results = predictor.predict_single(text, self.model_type)
            prediction, confidence = results[self.model_type]
            return {
                "sentiment_label": "positive" if int(prediction) == 1 else "negative",
                "confidence": float(confidence),
                "backend": "machine_learning",
                "model_type": self.model_type,
                "source_reference": str(model_dir),
            }
        except Exception as exc:
            return self._unavailable("dependency_or_runtime_error", str(exc))
        finally:
            try:
                sys.path.remove(str(model_dir))
            except ValueError:
                pass

    def _multilingual_transformer(self, text: str) -> dict[str, Any]:
        try:
            import torch
            from transformers import AutoModelForSequenceClassification, AutoTokenizer
        except ImportError as exc:
            return self._unavailable("dependency_missing", f"Install torch and transformers: {exc}")

        model_name = os.getenv("SENTIMENT_TRANSFORMER_MODEL", "tabularisai/multilingual-sentiment-analysis")
        local_path = self.cache_dir / "multilingual-sentiment-analysis"
        source = str(local_path) if local_path.exists() else model_name
        if not local_path.exists() and not self.auto_download:
            return self._unavailable(
                "model_missing",
                f"Model cache not found at {local_path}. Set SENTIMENT_MODEL_AUTO_DOWNLOAD=true to download {model_name}.",
            )

        try:
            tokenizer = AutoTokenizer.from_pretrained(source)
            model = AutoModelForSequenceClassification.from_pretrained(source)
            device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
            model.to(device)
            model.eval()
            inputs = tokenizer(text, max_length=512, padding=True, truncation=True, return_tensors="pt")
            inputs = {key: value.to(device) for key, value in inputs.items()}
            with torch.no_grad():
                outputs = model(**inputs)
                probabilities = torch.softmax(outputs.logits, dim=1)
                prediction = int(torch.argmax(probabilities, dim=1).item())
            labels = {
                0: "very_negative",
                1: "negative",
                2: "neutral",
                3: "positive",
                4: "very_positive",
            }
            if self.auto_download and not local_path.exists():
                local_path.mkdir(parents=True, exist_ok=True)
                tokenizer.save_pretrained(local_path)
                model.save_pretrained(local_path)
            return {
                "sentiment_label": labels.get(prediction, "neutral"),
                "confidence": float(probabilities[0][prediction].item()),
                "backend": "multilingual_transformer",
                "model": model_name,
                "device": str(device),
                "source_reference": str(local_path),
            }
        except Exception as exc:
            return self._unavailable("runtime_error", str(exc))

    def _qwen3(self, text: str) -> dict[str, Any]:
        qwen_dir = self.root / "WeiboSentiment_SmallQwen"
        sys.path.insert(0, str(qwen_dir))
        try:
            from predict_universal import Qwen3UniversalPredictor  # type: ignore

            predictor = Qwen3UniversalPredictor()
            model_type = os.getenv("QWEN3_SENTIMENT_MODEL_TYPE", "embedding")
            model_size = os.getenv("QWEN3_SENTIMENT_MODEL_SIZE", "0.6B")
            predictor.load_model(model_type, model_size)
            if not predictor.models:
                return self._unavailable("model_missing", "Qwen3 sentiment fine-tuned weights were not loaded")
            results = predictor.predict_single(text)
            first_name, (prediction, confidence) = next(iter(results.items()))
            return {
                "sentiment_label": "positive" if int(prediction) == 1 else "negative",
                "confidence": float(confidence),
                "backend": "qwen3",
                "model": first_name,
                "source_reference": str(qwen_dir),
            }
        except Exception as exc:
            return self._unavailable("dependency_or_runtime_error", str(exc))
        finally:
            try:
                sys.path.remove(str(qwen_dir))
            except ValueError:
                pass

    @staticmethod
    def _unavailable(status: str, message: str) -> dict[str, Any]:
        return {
            "status": status,
            "message": message,
            "sentiment_label": None,
            "confidence": 0.0,
        }
