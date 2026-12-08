"""Background tasks of the acquisition package."""
from tasks import register_display, register_task

from .inventory import RECORD_TASK, record_inventory


@register_task(RECORD_TASK)
def record_inventory_task(user_id=None, title_ids=None, dlc_ids=None, **kwargs):
    """Store a console inventory Sphaira reported while browsing the shop."""
    record_inventory(user_id, title_ids or [], dlc_ids)


@register_display(RECORD_TASK)
def _record_inventory_label(title_ids=None, dlc_ids=None, **kwargs):
    label = f'Record console inventory ({len(title_ids or [])} titles'
    if dlc_ids is not None:
        label += f', {len(dlc_ids)} DLC'
    return label + ')'
