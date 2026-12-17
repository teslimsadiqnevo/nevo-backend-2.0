def test_s134_no_reference_means_no_promise_of_one():
    from nevo.content_parsing.failures import FAILURE_REASONS, GENERIC_FAILURE, for_reply

    sentences = [GENERIC_FAILURE, *(sentence for _, sentence in FAILURE_REASONS)]
    for sentence in sentences:
        assert for_reply(sentence, "abc123def456") == sentence
        bare = for_reply(sentence, None)
        assert "reference" not in bare, bare
        assert bare.endswith(".") and "  " not in bare and " ," not in bare
    assert for_reply(None, None) is None
