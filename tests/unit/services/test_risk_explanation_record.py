"""The reasons behind a risk decision are stored with it.

The engine recorded them only in the [RISK WHY] debug log, so a monitoring
consumer could show a login's risk level but not why it got it.
"""

from src.service.decision import DecisionService


def bare_service() -> DecisionService:
    """Built without __init__, which needs Redis and a request payload."""
    return DecisionService.__new__(DecisionService)


def test_record_holds_the_mode_and_the_reasons_in_order():
    service = bare_service()
    service._why("2 signal(s) differ from this user's norm: browser and device.")
    service._why("Raising to Risk 3.")

    assert service._explanation_record("weight") == {
        "mode": "weight",
        "reasons": [
            "2 signal(s) differ from this user's norm: browser and device.",
            "Raising to Risk 3.",
        ],
    }


def test_record_is_a_copy_of_the_reasons():
    """The record is handed to the ORM object before the decision is logged, so a
    step added afterwards must not change what is being stored.
    """
    service = bare_service()
    service._why("first")
    record = service._explanation_record("bayesian")
    service._why("second")

    assert record["reasons"] == ["first"]


def test_record_with_no_reasons_is_an_empty_list():
    assert bare_service()._explanation_record("weight") == {
        "mode": "weight",
        "reasons": [],
    }
