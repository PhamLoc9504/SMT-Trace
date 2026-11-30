from dataclasses import FrozenInstanceError

import pytest

from smt_trace.common.result import ResultObject


def test_defaults():
    result = ResultObject(True)

    assert (result.success, result.data, result.message, result.error) == (True, None, "", None)


def test_is_immutable():
    result = ResultObject(False, message="failed", error="boom")

    with pytest.raises(FrozenInstanceError):
        result.success = True
