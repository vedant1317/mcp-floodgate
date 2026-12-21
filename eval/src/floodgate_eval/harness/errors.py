"""Errors the harness turns into a case status."""


class BudgetExceeded(Exception):
    """A request was refused, unsent, because it could pass the spending cap.

    The case it belongs to is recorded as `budget_stopped`.
    """
