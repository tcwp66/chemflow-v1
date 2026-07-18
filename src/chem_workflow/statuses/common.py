from enum import StrEnum


class ModuleStatus(StrEnum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    SUCCESS = "SUCCESS"
    NO_DATA = "NO_DATA"
    REVIEW_REQUIRED = "REVIEW_REQUIRED"
    FAILED = "FAILED"
    BLOCKED_DEPENDENCY = "BLOCKED_DEPENDENCY"


REUSABLE_STATUSES = {
    ModuleStatus.SUCCESS,
    ModuleStatus.NO_DATA,
    ModuleStatus.REVIEW_REQUIRED,
}

BLOCKING_STATUSES = {
    ModuleStatus.FAILED,
    ModuleStatus.BLOCKED_DEPENDENCY,
}
