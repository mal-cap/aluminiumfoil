"""Background tasks of the acquisition package."""
from tasks import FIXED_GROUP_LIMITS, register_display, register_task

from .inventory import RECORD_TASK, record_inventory

# One inventory report at a time, across every worker: two running at once would race
# on the same user's rows, and a later report could land before an earlier one. A fixed
# limit, since it is a correctness requirement rather than a tuning knob.
INVENTORY_GROUP = 'inventory'
FIXED_GROUP_LIMITS[INVENTORY_GROUP] = 1


@register_task(RECORD_TASK, group=INVENTORY_GROUP)
def record_inventory_task(user_id=None, title_ids=None, dlc_ids=None, **kwargs):
    """Store a console inventory Sphaira reported while browsing the shop."""
    record_inventory(user_id, title_ids or [], dlc_ids)


@register_display(RECORD_TASK)
def _record_inventory_label(title_ids=None, dlc_ids=None, **kwargs):
    label = f'Record console inventory ({len(title_ids or [])} titles'
    if dlc_ids is not None:
        label += f', {len(dlc_ids)} DLC'
    return label + ')'
