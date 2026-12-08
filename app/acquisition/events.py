"""Realtime topic `requests`: tells open Requests pages to refetch.

Requests, the inventory and ownership change in other processes too, so the topic is
polled. It carries only a revision - the same fingerprint the wanted cache keys on -
and pages reload the list over HTTP when it moves, which keeps per-user fields such
as "can I delete this" out of a broadcast.
"""
import realtime

from .wanted import state_fingerprint

_last = {'revision': None}


def requests_snapshot():
    return {'revision': state_fingerprint()}


def requests_poll():
    revision = state_fingerprint()
    if revision == _last['revision']:
        return []
    _last['revision'] = revision
    return [('update', {'revision': revision})]


realtime.register_topic('requests', access='shop', snapshot=requests_snapshot,
                        poll=requests_poll)
