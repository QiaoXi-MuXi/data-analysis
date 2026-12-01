# -*- coding: utf-8 -*-
"""Compatibility shim over the real Nanoindentation Analysis style adapter.

History: this file was a P2 stub that only delegated to ``sci-pic`` helpers and
never touched the real ``nano_config.py`` / ``nano_plots.py`` implementation.
P2A moved the real adapter into
``Nanoindentation Analysis/nano_style.py``.  This shim keeps the historical
module path resolvable (some callers / tests load this file by path) and
re-exports the public names backed by the real implementation.
"""
from __future__ import annotations

import sys
from pathlib import Path

WORKSPACE_ROOT = Path(__file__).resolve().parents[1]
_NANO_DIR = WORKSPACE_ROOT / "Nanoindentation Analysis"
for _p in (str(_NANO_DIR), str(WORKSPACE_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from plot_style import (  # noqa: E402
    StyleInputError as StyleResolutionError,
    style_context as shared_style_context,
)

# Frozen sci-pic registry helpers kept for the legacy dynamic-import path.
sys.path.insert(0, str(WORKSPACE_ROOT / "sci-pic"))
from style_integration import (  # noqa: E402
    resolved_config_payload as _scipic_payload,
    resolve_project_style,
    write_resolved_config as _scipic_write,
)

from nano_style import (  # noqa: E402
    NANO_ENERGY_RAMP_V1 as NANO_ENERGY_RAMP,
    NANO_PROJECT_DEFAULTS,
    STYLE_GLOBAL_KEYS as NANO_GLOBAL_STYLE_KEYS,
    build_state,
    project_defaults,
    resolve_nano_style,
    resolved_config_payload,
    write_resolved_config,
)

NANO_GLOBAL_KEYS = ("绘图dpi", "输出格式", "能量色阶", "端点边距", "样品配色") + \
    NANO_GLOBAL_STYLE_KEYS


def nano_project_defaults(cfg=None):
    """Project defaults compatible with the legacy callable interface."""
    return dict(project_defaults(cfg))


def plot_with_style(series, settings=None, *, config_path=None, cfg=None,
                    explicit_overrides=None, row_settings=None, strict=False,
                    resolved_config_path=None, renderer=None):
    """Style-only entry point.

    ``series`` is an iterable of ``(label, values)``.  The real renderer lives
    in ``nano_plots``; without one supplied, the function returns the resolved
    style, sources and the machine-readable resolved configuration for
    inspection.  No figure is rendered here.
    """
    state = build_state(cfg, settings, cli_overrides=explicit_overrides,
                        workbook_name=Path(config_path).name if config_path else None)
    payload = resolved_config_payload(state, project="nano")
    if resolved_config_path:
        write_resolved_config(resolved_config_path, state, project="nano")
    if renderer is None:
        return {
            "project": "nano",
            "series": [(label, tuple(values)) for label, values in series],
            "style": state.style,
            "sources": state.sources,
            "units": state.units,
            "resolved_config": payload,
            "energy_ramp": NANO_ENERGY_RAMP,
        }
    return renderer(series, state.style, state.sources)


__all__ = [
    "NANO_ENERGY_RAMP", "NANO_GLOBAL_STYLE_KEYS", "NANO_GLOBAL_KEYS",
    "StyleResolutionError", "shared_style_context", "nano_project_defaults",
    "resolve_nano_style", "plot_with_style", "resolved_config_payload",
    "write_resolved_config",
]
