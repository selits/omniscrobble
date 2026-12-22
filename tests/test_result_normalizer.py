from app.services.result_normalizer import normalize_result, trakt_history_result, trakt_rating_result


def test_normalizes_success_and_intentional_skip():
    assert normalize_result({"status": "success"}).state == "success"
    assert normalize_result(503).retryable is True
    assert normalize_result(409).state == "success"
    skipped = normalize_result({"status": "skipped", "reason": "Unsupported live playback"})
    assert (skipped.state, skipped.category, skipped.retryable) == ("skipped", "intentional_skip", False)


def test_normalizes_nested_idempotent_conflict_as_success():
    normalized = normalize_result({"status": "error", "code": 409, "detail": "already recorded"})
    assert normalized.state == "success"
    assert normalized.retryable is False


def test_normalizes_transient_http_and_network_errors():
    for result in (
        {"status": 429, "error": "rate limited"},
        {"status": "error", "code": 503},
        {"status": "error", "error": "HTTP 503 Service Unavailable"},
        {"status": "error", "error": "network timeout"},
        {"status": "slow_down"},
    ):
        normalized = normalize_result(result)
        assert (normalized.state, normalized.category, normalized.retryable) == ("failed", "transient", True)


def test_normalizes_permanent_and_authorization_errors():
    unauthorized = normalize_result({"status": "error", "code": 401, "detail": "private response"})
    assert (unauthorized.state, unauthorized.category, unauthorized.retryable) == (
        "failed",
        "authorization_or_configuration",
        False,
    )
    assert normalize_result({"status": 404, "error": "Not found"}).category == "permanent"


def test_collection_limit_is_permanent_and_not_automatically_retryable():
    normalized = normalize_result(
        {"status": 420, "code": "collection_limit_reached", "error": "collection_limit_reached"}
    )
    assert (normalized.state, normalized.category, normalized.retryable) == (
        "failed",
        "collection_limit_reached",
        False,
    )


def test_nested_delivery_aggregates_errors_before_successes():
    result = normalize_result({"trakt": {"status": "success"}, "simkl": {"status": "error", "code": 503}})
    assert (result.state, result.category, result.retryable) == ("failed", "transient", True)


def test_trakt_history_requires_zero_additions_and_an_explicit_unmatched_item():
    missing = {"movies": [{"ids": {"tmdb": 42}}]}
    response = {"added": {"movies": 0}, "not_found": missing}
    classified = trakt_history_result(response)
    assert normalize_result(classified).category == "permanent"
    assert classified["not_found"] == missing
    for unchanged in (
        {"added": {"movies": 1}, "not_found": missing},
        {"added": {"movies": 0}, "not_found": {}},
        {**response, "error": "Unauthorized", "status": 401},
        {**response, "status": 409},
        {**response, "status": 503},
        {**response, "send_blocked": True},
    ):
        assert trakt_history_result(unchanged) is unchanged


def test_trakt_rating_marks_explicit_unmatched_item_as_rejected():
    missing = {"movies": [{"ids": {"tmdb": 42}}]}
    response = {"added": {"movies": 0}, "not_found": missing}

    classified = trakt_rating_result(response)

    assert normalize_result(classified).category == "permanent"
    assert classified["error"] == "Trakt did not match the rated item."
    assert classified["not_found"] == missing
    for unchanged in (
        {"added": {"movies": 1}, "not_found": missing},
        {"added": {"movies": 0}, "not_found": {}},
        {**response, "error": "Unauthorized", "status": 401},
        {**response, "status": 503},
        {**response, "send_blocked": True},
    ):
        assert trakt_rating_result(unchanged) is unchanged
