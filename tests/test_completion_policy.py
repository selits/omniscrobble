import pytest

from app.services.completion_policy import CompletionPolicy
from app.services.decision_trace import build_threshold_step


class Settings:
    def __init__(self, threshold: float = 90.0):
        self.threshold = threshold

    def get_effective_threshold(self, media_type: str) -> float:
        return self.threshold if media_type == "movie" else 80.0


def test_completion_policy_enforces_effective_threshold_boundaries():
    policy = CompletionPolicy(Settings())

    assert not policy.decide("movie", 89.9).eligible
    assert policy.decide("movie", 90).eligible
    assert not policy.decide("episode", 79.9).eligible
    assert policy.decide("episode", 80).eligible


def test_completion_policy_defers_missing_or_non_finite_progress():
    policy = CompletionPolicy(Settings())

    assert policy.decide("movie", None).reason == "below_completion_threshold"
    assert policy.decide("movie", float("nan")).progress is None
    assert not policy.decide("movie", float("inf")).eligible


@pytest.mark.parametrize("threshold", [50.0, 80.0, 90.0, 95.0])
def test_completion_policy_preserves_precision_at_supported_thresholds(threshold):
    policy = CompletionPolicy(Settings(threshold))

    below = policy.decide("movie", threshold - 0.1)
    at = policy.decide("movie", threshold)

    assert not below.eligible
    assert below.progress == threshold - 0.1
    assert at.eligible
    assert at.progress == threshold


def test_manual_history_is_explicitly_exempt_from_automatic_threshold():
    decision = CompletionPolicy(Settings()).decide("movie", 0, manual=True)

    assert decision.eligible
    assert decision.reason == "manual_override"


def test_scrobble_decision_trace_uses_reported_progress():
    below = build_threshold_step(
        event="media.scrobble", media_type="movie", progress=80, threshold=90
    )
    met = build_threshold_step(
        event="media.scrobble", media_type="movie", progress=90, threshold=90
    )

    assert below["status"] == "skip"
    assert "80.0% < 90.0%" in below["detail"]
    assert met["status"] == "pass"
    assert "90.0% >= 90.0%" in met["detail"]
