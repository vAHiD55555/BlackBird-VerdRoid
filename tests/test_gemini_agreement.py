"""The on-duty Gemini prompts must carry the shared agreement with the operator."""
from blackbird.live import gemini_onduty as go


def test_agreement_states_trade_count_is_not_a_veto_reason():
    assert "up to three positions at a time, one per symbol" in go.AGREEMENT
    assert "Trade count alone is NOT danger" in go.AGREEMENT
    assert "VETO only for real danger" in go.AGREEMENT


def test_both_prompts_include_the_agreement():
    for prompt in (go.WATCH_PROMPT, go.VETO_PROMPT):
        assert go.AGREEMENT in prompt
        assert "0.5% of equity" in prompt
