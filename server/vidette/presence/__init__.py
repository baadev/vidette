"""The presence watch (ADR-0051): a person who stands still near the house.

A camera records on motion; someone who stops makes none, so the clip ends while they
are still there. After a clip in which a person was seen, `vidette serve` keeps looking
at the camera's ring every few seconds, at the place that person was, until they leave:
the collector keeps that stretch as clips, and a stay longer than a minute is judged.
"""
