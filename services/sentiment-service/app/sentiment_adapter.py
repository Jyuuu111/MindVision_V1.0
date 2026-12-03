from __future__ import annotations

from model_runtime import SentimentModelRuntime


NEGATIVE_WORDS = {"恐慌", "封锁", "抢购", "伤亡", "污染", "中毒", "暴雷", "崩盘", "失望", "愤怒"}
POSITIVE_WORDS = {"稳定", "澄清", "恢复", "安全", "辟谣", "改善", "顺利"}


class SentimentAdapter:
    """Facade for migrated BettaFish sentiment capability."""

    def analyze(self, text: str) -> dict:
        runtime = SentimentModelRuntime()
        model_result = runtime.analyze(text)
        if model_result and model_result.get("sentiment_label"):
            return model_result

        target = text or ""
        negative = sum(1 for word in NEGATIVE_WORDS if word in target)
        positive = sum(1 for word in POSITIVE_WORDS if word in target)
        if negative > positive:
            label = "negative"
        elif positive > negative:
            label = "positive"
        else:
            label = "neutral"
        confidence = min(0.9, 0.45 + abs(negative - positive) * 0.12)
        return {
            "sentiment_label": label,
            "confidence": round(confidence, 2),
            "matched_negative_words": [word for word in NEGATIVE_WORDS if word in target],
            "matched_positive_words": [word for word in POSITIVE_WORDS if word in target],
            "source_reference": "services/sentiment-service/app/sentiment_model",
            "backend": "lexicon",
            "model_runtime": model_result,
        }

    def inventory(self) -> dict:
        return SentimentModelRuntime().inventory()

    def capabilities(self) -> dict:
        runtime = SentimentModelRuntime()
        return {
            "name": "SentimentAnalysisModel",
            "source_path": "services/sentiment-service/app/sentiment_model",
            "features": [
                "lexicon fallback",
                "machine-learning model loader",
                "multilingual transformer inference",
                "Qwen3 fine-tuned sentiment inference",
            ],
            "runtime": runtime.inventory(),
            "mvp_mode": "local-model-adapter" if runtime.backend != "lexicon" else "lexicon-fallback",
        }
