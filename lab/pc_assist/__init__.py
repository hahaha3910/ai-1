"""Synthetic PoC for safe PC observation and input result guidance.

``observer_poc`` holds the synthetic snapshot/egress library. The isolated
collector preparation (adapter protocol, fail-closed Windows stub, synthetic
adapter, fail-closed collector, read-only custom STOP marker resolution,
diagnostics CLI and the COMMAND_CENTER summary formatter) lives in
``collector_adapters``, ``synthetic_adapter``, ``collector``, ``stop_markers``,
``collector_cli`` and ``command_center_bridge``.
"""
