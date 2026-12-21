"""Records are stored, and reported, with floats rounded to 3 places."""

from floodgate_eval.contracts import Record


def _round(value):
    if isinstance(value, float):
        return round(value, 3) + 0.0  # never -0.0
    if isinstance(value, dict):
        return {key: _round(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_round(item) for item in value]
    return value


def rounded[R: Record](record: R) -> R:
    return type(record).model_validate(_round(record.model_dump()))
