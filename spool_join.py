"""Prusa XL spool-join post-processor for OrcaSlicer plain-text G-code.

Shows a dialog before exporting / sending so the user can assign one
backup tool per used tool.  Emits M864 commands that tell the Prusa XL
firmware which tool to continue with when a spool runs out.
"""

from __future__ import annotations

import argparse
import os
from dataclasses import dataclass, field
from pathlib import Path
import re
import sys
import tempfile


# ---------------------------------------------------------------------------
# G-code parsing
# ---------------------------------------------------------------------------

BLOCK_BEGIN = "; --- spool-join begin ---"
BLOCK_END = "; --- spool-join end ---"

# Bare tool-select command at the start of a line: T0 … T15 (not T255 parking).
_TOOL_CMD_RE = re.compile(r"^T(\d{1,2})(?:\s|$)")

# Header comment written by OrcaSlicer / PrusaSlicer.
_FILAMENT_TYPE_RE = re.compile(
    r"^;\s*filament_type\s*=\s*(.+)$", re.MULTILINE,
)


@dataclass
class SliceInfo:
    """Filament assignments and tool usage parsed from G-code and environment."""

    materials: dict[int, str] = field(default_factory=dict)
    used_tools: set[int] = field(default_factory=set)
    warnings: list[str] = field(default_factory=list)


def _split_values(raw: str) -> list[str]:
    """Split a semicolon- or comma-separated value list."""
    sep = ";" if ";" in raw else ","
    return [s.strip() for s in raw.split(sep)]


def parse_gcode(text: str) -> SliceInfo:
    """Extract tool assignments and usage from plain-text G-code."""
    info = SliceInfo()

    # --- material types (env var preferred, header comment as fallback) ---
    env_types = os.environ.get("SLIC3R_FILAMENT_TYPE", "")
    if env_types.strip():
        types = _split_values(env_types)
    else:
        m = _FILAMENT_TYPE_RE.search(text)
        types = _split_values(m.group(1)) if m else []
    for idx, mat in enumerate(types):
        if mat:
            info.materials[idx] = mat

    # --- used tools and external mapping commands ---
    in_block = False
    has_ext_m864 = False
    has_ext_m863 = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped == BLOCK_BEGIN:
            in_block = True
            continue
        if stripped == BLOCK_END:
            in_block = False
            continue
        if in_block or stripped.startswith(";"):
            continue
        m = _TOOL_CMD_RE.match(stripped)
        if m:
            tool = int(m.group(1))
            if tool <= 15:
                info.used_tools.add(tool)
        if not has_ext_m864 and stripped.startswith("M864"):
            has_ext_m864 = True
        if not has_ext_m863 and stripped.startswith("M863"):
            has_ext_m863 = True

    if has_ext_m864:
        info.warnings.append(
            "Existing M864 (spool join) commands found outside our block."
        )
    if has_ext_m863:
        info.warnings.append(
            "Existing M863 (tool remap) commands found — check for conflicts."
        )

    # Single-tool print with no explicit T command → assume T0.
    if not info.used_tools and info.materials:
        info.used_tools.add(0)

    return info


# ---------------------------------------------------------------------------
# Compatibility logic
# ---------------------------------------------------------------------------


def compatible_backups(info: SliceInfo, source: int) -> list[int]:
    """Return unused tool indices whose material matches *source* (case-insensitive)."""
    src_mat = info.materials.get(source, "").upper()
    if not src_mat:
        return []
    return sorted(
        idx
        for idx, mat in info.materials.items()
        if idx not in info.used_tools
        and idx != source
        and mat.upper() == src_mat
    )


# ---------------------------------------------------------------------------
# GTK 4 dialog
# ---------------------------------------------------------------------------


def ask_spool_join(job: str, info: SliceInfo) -> dict[int, int] | None:
    """Show a dialog; return ``{source_tool: backup_tool}`` or *None* on cancel."""
    import gi

    gi.require_version("Gtk", "4.0")
    from gi.repository import GLib, Gtk

    loop = GLib.MainLoop()
    result: dict[int, int] | None = None
    combos: dict[int, Gtk.ComboBoxText] = {}

    window = Gtk.Window(title="Spool Join")
    root = Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL,
        spacing=12,
        margin_top=18,
        margin_bottom=18,
        margin_start=18,
        margin_end=18,
    )
    window.set_child(root)
    root.append(Gtk.Label(label=job, wrap=True, max_width_chars=56))
    root.append(
        Gtk.Label(
            label="Assign a backup tool per used tool (OrcaSlicer assignments).",
            wrap=True,
            max_width_chars=56,
        )
    )

    if info.warnings:
        for w in info.warnings:
            root.append(Gtk.Label(label=f"\u26a0 {w}", wrap=True, max_width_chars=56))

    grid = Gtk.Grid(row_spacing=8, column_spacing=12)
    grid.attach(Gtk.Label(label="Tool", xalign=0), 0, 0, 1, 1)
    grid.attach(Gtk.Label(label="Material", xalign=0), 1, 0, 1, 1)
    grid.attach(Gtk.Label(label="Backup", xalign=0), 2, 0, 1, 1)
    row = 1
    for tool in sorted(info.used_tools):
        mat = info.materials.get(tool, "?")
        backups = compatible_backups(info, tool)
        grid.attach(Gtk.Label(label=f"T{tool}", xalign=0), 0, row, 1, 1)
        grid.attach(Gtk.Label(label=mat, xalign=0), 1, row, 1, 1)
        combo = Gtk.ComboBoxText()
        combo.append("none", "None")
        for b in backups:
            b_mat = info.materials.get(b, "?")
            combo.append(str(b), f"T{b} ({b_mat})")
        combo.set_active_id("none")
        combos[tool] = combo
        grid.attach(combo, 2, row, 1, 1)
        row += 1
    root.append(grid)

    error_label = Gtk.Label(label="", wrap=True, max_width_chars=56)
    root.append(error_label)

    actions = Gtk.Box(spacing=8, halign=Gtk.Align.END)
    cancel_btn = Gtk.Button(label="Cancel")
    apply_btn = Gtk.Button(label="Continue")
    actions.append(cancel_btn)
    actions.append(apply_btn)
    root.append(actions)
    window.set_default_widget(apply_btn)

    def accept(_btn):
        nonlocal result
        mapping: dict[int, int] = {}
        seen: set[int] = set()
        for src, combo in combos.items():
            active = combo.get_active_id()
            if active is not None and active != "none":
                backup = int(active)
                if backup in seen:
                    error_label.set_label(
                        f"T{backup} is assigned as backup more than once."
                    )
                    return
                seen.add(backup)
                mapping[src] = backup
        result = mapping
        window.close()

    apply_btn.connect("clicked", accept)
    cancel_btn.connect("clicked", lambda _: window.close())
    window.connect("close-request", lambda _: loop.quit())
    window.present()
    loop.run()
    return result


# ---------------------------------------------------------------------------
# G-code rewriting
# ---------------------------------------------------------------------------


def build_spool_join_block(
    mapping: dict[int, int], newline: str = "\n"
) -> str:
    """Return the marked G-code block with M864 commands.

    M864 uses 1-based tool numbering (T0 → 1, T1 → 2, …) as documented at
    https://help.prusa3d.com/article/buddy-firmware-specific-g-code-commands_633112
    """
    if not mapping:
        return ""
    lines: list[str] = [BLOCK_BEGIN, "M864 R ; reset spool join"]
    for src in sorted(mapping):
        backup = mapping[src]
        lines.append(
            f"M864 J A{src + 1} B{backup + 1} ; T{src} -> T{backup}"
        )
    lines.append(BLOCK_END)
    return newline.join(lines) + newline


def rewrite_gcode(path: Path, mapping: dict[int, int]) -> None:
    """Atomically insert or replace the spool-join block in *path*."""
    with path.open("r", encoding="utf-8", errors="surrogateescape", newline="") as f:
        text = f.read()

    cleaned = _remove_block(text)

    if not mapping:
        if cleaned != text:
            _atomic_write(path, cleaned)
        return

    newline = "\r\n" if "\r\n" in text[:4096] else "\n"
    block = build_spool_join_block(mapping, newline)

    pos = _find_first_tool_pos(cleaned)
    if pos is not None:
        result = cleaned[:pos] + block + cleaned[pos:]
    else:
        result = block + cleaned

    _atomic_write(path, result)


def _remove_block(text: str) -> str:
    """Return *text* with our marked block removed."""
    begin = text.find(BLOCK_BEGIN)
    if begin == -1:
        return text
    end = text.find(BLOCK_END, begin)
    if end == -1:
        return text
    end_of_line = text.find("\n", end)
    if end_of_line == -1:
        end_of_line = len(text)
    else:
        end_of_line += 1
    return text[:begin] + text[end_of_line:]


def _find_first_tool_pos(text: str) -> int | None:
    """Return the char offset of the first non-comment T<n> line."""
    offset = 0
    for line in text.splitlines(keepends=True):
        stripped = line.lstrip()
        if not stripped.startswith(";"):
            m = _TOOL_CMD_RE.match(stripped)
            if m and int(m.group(1)) <= 15:
                return offset
        offset += len(line)
    return None


def _atomic_write(path: Path, text: str) -> None:
    """Write *text* to a temp file then atomically replace *path*."""
    with tempfile.NamedTemporaryFile(
        mode="w",
        dir=path.parent,
        delete=False,
        encoding="utf-8",
        errors="surrogateescape",
        newline="",
    ) as tmp:
        temp = Path(tmp.name)
        try:
            tmp.write(text)
            tmp.close()
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("gcode", type=Path)
    path = parser.parse_args().gcode

    try:
        with path.open("r", encoding="utf-8", errors="surrogateescape", newline="") as f:
            text = f.read()

        if (
            not text
            or text[:4] in ("GCDE", "PK\x03\x04")
            or "\0" in text[:4096]
        ):
            raise ValueError("Expected a non-empty plain-text G-code file.")

        info = parse_gcode(text)
        if not info.materials:
            raise ValueError(
                "No filament assignments found.  Check that OrcaSlicer is "
                "configured for a multi-tool Prusa XL profile."
            )

        job = os.getenv("SLIC3R_PP_OUTPUT_NAME") or path.name
        mapping = ask_spool_join(Path(job).name, info)
        if mapping is None:
            print("Spool Join: cancelled by user.", file=sys.stderr)
            return 1

        rewrite_gcode(path, mapping)

    except (OSError, ImportError, RuntimeError, ValueError) as error:
        print(f"Spool Join: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
