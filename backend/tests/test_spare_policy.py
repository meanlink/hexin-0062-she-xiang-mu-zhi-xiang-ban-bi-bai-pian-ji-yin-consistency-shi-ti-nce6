"""资格判定与配片裁决的纯领域测试。"""
from domain import spare_policy
from domain.spare_contracts import LoanApplicationInput


class TestEligibility:
    def test_limit_is_inclusive_at_exactly_eight_points(self):
        eligible, reason = spare_policy.evaluate_eligibility(0.08, 0.08)
        assert eligible is True and reason is None

    def test_one_hundredth_point_over_excludes(self):
        eligible, reason = spare_policy.evaluate_eligibility(0.0801, 0.08)
        assert eligible is False and reason == "bass_delta_over_limit"

    def test_well_inside_limit_passes(self):
        assert spare_policy.evaluate_eligibility(0.05, 0.08) == (True, None)

    def test_points_and_ratio_inputs_are_equivalent(self):
        body_points = LoanApplicationInput(
            spare_set_code="SP-1", round_no=1, class_role="morning",
            clamp_id="C-1", bass_delta_points=8.0,
        )
        body_ratio = LoanApplicationInput(
            spare_set_code="SP-1", round_no=1, class_role="morning",
            clamp_id="C-1", bass_delta=0.08,
        )
        assert body_points.delta_ratio == body_ratio.delta_ratio == 0.08
        assert body_points.limit_ratio == 0.08

    def test_exactly_one_measure_required(self):
        import pytest
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            LoanApplicationInput(
                spare_set_code="SP-1", round_no=1, class_role="morning",
                clamp_id="C-1",
            )
        with pytest.raises(ValidationError):
            LoanApplicationInput(
                spare_set_code="SP-1", round_no=1, class_role="morning",
                clamp_id="C-1", bass_delta=0.08, bass_delta_points=8.0,
            )


def _app(role, eligible=True):
    return {"class_role": role, "eligible": eligible}


class TestAllocation:
    def test_morning_takes_whole_pair_when_eligible(self):
        grants = spare_policy.decide_allocation(
            [_app("morning"), _app("evening_a"), _app("evening_b")]
        )
        assert grants["morning"] == ["left", "right"]
        assert grants["evening_a"] == [] and grants["evening_b"] == []

    def test_two_evening_classes_share_the_pair_without_morning(self):
        grants = spare_policy.decide_allocation(
            [_app("morning", False), _app("evening_a"), _app("evening_b")]
        )
        assert grants["morning"] == []
        assert grants["evening_a"] == ["left"]
        assert grants["evening_b"] == ["right"]

    def test_at_least_one_class_fully_equipped_when_feasible(self):
        # 只有晚课 A 合格：单片即可配齐一个班
        grants = spare_policy.decide_allocation(
            [_app("morning", False), _app("evening_a"), _app("evening_b", False)]
        )
        assert grants["evening_a"] == ["left"]
        assert sum(1 for pieces in grants.values() if pieces) == 1

    def test_no_eligible_application_grants_nothing(self):
        grants = spare_policy.decide_allocation(
            [_app(r, False) for r in spare_policy.CLASS_ORDER]
        )
        assert grants == {"morning": [], "evening_a": [], "evening_b": []}

    def test_never_double_books_a_piece(self):
        import itertools

        for flags in itertools.product([True, False], repeat=3):
            apps = [_app(role, ok) for role, ok in zip(spare_policy.CLASS_ORDER, flags)]
            grants = spare_policy.decide_allocation(apps)
            used = [piece for pieces in grants.values() for piece in pieces]
            assert len(used) == len(set(used))

    def test_morning_ineligible_but_evening_b_only_gets_right(self):
        grants = spare_policy.decide_allocation(
            [_app("morning", False), _app("evening_a", False), _app("evening_b")]
        )
        assert grants["evening_b"] == ["right"]
