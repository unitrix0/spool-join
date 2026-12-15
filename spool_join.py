# /// script
# requires-python = ">=3.12"
# dependencies = []
#
# [tool.orcaslicer.plugin]
# name = "Spool Join"
# description = "Assign unused Prusa XL tools as same-material backups at G-code export."
# version = "1.0.0"
# ///
"""Prusa XL spool join for OrcaSlicer's slicing pipeline."""

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import tempfile

import orca


# ---------------------------------------------------------------------------
# G-code parsing
# ---------------------------------------------------------------------------

BLOCK_BEGIN = "; --- spool-join begin ---"
BLOCK_END = "; --- spool-join end ---"

# Bare tool-select command at the start of a line: T0 … T15 (not T255 parking).
_TOOL_CMD_RE = re.compile(r"^[ \t]*T(0?[0-9]|1[0-5])(?=\s|;|$)", re.MULTILINE)
_MAPPING_CMD_RE = re.compile(r"^[ \t]*(M86[34])(?=\s|;|$)", re.MULTILINE)
_BLOCK_MARKER_RE = re.compile(
    rf"^[ \t]*({re.escape(BLOCK_BEGIN)}|{re.escape(BLOCK_END)})[ \t]*\r?(?:\n|$)",
    re.MULTILINE,
)

# Header comment written by OrcaSlicer / PrusaSlicer.
_FILAMENT_TYPE_RE = re.compile(
    r"^;[ \t]*filament_type[ \t]*=[ \t]*([^\r\n]+)", re.MULTILINE,
)


@dataclass
class SliceInfo:
    """Filament assignments and tool usage for one export."""

    materials: dict[int, str] = field(default_factory=dict)
    used_tools: set[int] = field(default_factory=set)
    warnings: list[str] = field(default_factory=list)
    cleaned_gcode: str = field(default="", repr=False)


def parse_materials(raw: str) -> dict[int, str]:
    """Keep the original tool indices, including gaps in the filament list."""
    sep = ";" if ";" in raw else ","
    return {
        idx: material
        for idx, value in enumerate(raw.split(sep))
        if (material := value.strip().strip('"'))
    }


def parse_gcode(text: str, filament_type: str = "") -> SliceInfo:
    """Prefer the resolved slice configuration over the G-code header."""
    cleaned = _remove_block(text)
    if not filament_type.strip():
        match = _FILAMENT_TYPE_RE.search(cleaned)
        filament_type = match.group(1) if match else ""
    info = SliceInfo(materials=parse_materials(filament_type), cleaned_gcode=cleaned)

    # Scan commands without allocating one Python string per G-code line.
    info.used_tools = {int(m[1]) for m in _TOOL_CMD_RE.finditer(cleaned)}
    external = set(_MAPPING_CMD_RE.findall(cleaned))
    if "M864" in external:
        info.warnings.append("Existing M864 commands found outside the Spool Join block.")
    if "M863" in external:
        info.warnings.append("Existing M863 tool remapping commands found.")

    # A print with no explicit tool command starts on T0.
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
# Preset configuration
# ---------------------------------------------------------------------------

XL_TOOLS = {str(i): i for i in range(5)}


def configured_backups(config: str) -> dict[int, int]:
    """Read the effective capability settings, including preset overrides."""
    settings = json.loads(config)
    rules = settings.get("backups", {}) if isinstance(settings, dict) else None
    if not isinstance(rules, dict):
        raise ValueError("Expected Spool Join settings with a backups object.")

    backups = {}
    for key, target in rules.items():
        if (
            key not in XL_TOOLS
            or type(target) is not int
            or target not in XL_TOOLS.values()
        ):
            raise ValueError("Spool Join requires tool numbers from T0 to T4.")
        source = XL_TOOLS[key]
        if source == target:
            raise ValueError(f"T{source} cannot back itself up.")
        if target in backups.values():
            raise ValueError(f"T{target} is assigned as backup more than once.")
        backups[source] = target
    return backups


def active_backups(info: SliceInfo, backups: dict[int, int]) -> dict[int, int]:
    """Only apply rules for tools used by this job. Never silently lose a backup."""
    if not info.materials:
        raise ValueError("No filament assignments found. Check the Prusa XL profile.")
    active = {src: dst for src, dst in backups.items() if src in info.used_tools}
    if active and info.warnings:
        raise ValueError(" ".join(info.warnings) + " Resolve the conflict before exporting.")
    for source, target in active.items():
        if target in info.used_tools:
            raise ValueError(f"Backup T{target} for T{source} is used in this print.")
        if target not in compatible_backups(info, source):
            raise ValueError(
                f"T{source} ({info.materials.get(source, 'unassigned')}) and backup "
                f"T{target} ({info.materials.get(target, 'unassigned')}) "
                "must have the same material."
            )
    return active


# The settings page runs in OrcaSlicer's sandboxed configuration frame. The
# slicing worker must never wait on a dialog owned by the main thread.
CONFIG_UI = """<!doctype html>
<html><head><meta charset="utf-8">
<style>
  body { color:var(--orca-fg); background:var(--orca-bg); font:14px var(--orca-font, sans-serif); margin:16px }
  :root[data-orca-theme="dark"] { color-scheme:dark }
  p { line-height:1.45; margin:0 0 12px }
  table { text-align:left; border-collapse:collapse; width:100% }
  th, td { padding:6px; border-bottom:1px solid var(--orca-border) }
  select, button { font:inherit; padding:5px 10px; border-radius:5px; cursor:pointer }
  select { width:100% }
  button { background:var(--orca-accent); color:var(--orca-accent-fg); border:0 }
  footer { margin-top:14px; display:flex; align-items:center; gap:12px }
  output { flex:1 }
</style></head><body>
<p>Choose backups for your Prusa XL. Only tools used in the print activate a rule.
Each backup must be unused and have the same material at export.</p>
<form>
<table>
<thead><tr><th>Tool</th><th>Material</th><th>Backup</th></tr></thead>
<tbody></tbody>
</table>
<footer><output role="status"></output><button type="submit">Save backups</button></footer>
</form>
<script>
const materials = __MATERIALS__;
const form = document.querySelector("form");
const statusText = form.querySelector("output");
const tools = [0, 1, 2, 3, 4];
const hasMaterials = Object.keys(materials).length > 0;
const selects = tools.map(source => {
  const row = document.querySelector("tbody").insertRow();
  row.insertCell().textContent = "T" + source;
  row.insertCell().textContent = materials[source] || "—";
  const select = document.createElement("select");
  select.setAttribute("aria-label", "Backup for T" + source);
  row.insertCell().append(select);
  return select;
});

function load(config) {
  const readOnly = window.orca.getContext?.().readOnly || false;
  form.querySelector("button").disabled = readOnly;
  selects.forEach((select, source) => {
    const saved = config.backups?.[source];
    select.disabled = readOnly;
    select.replaceChildren(new Option("None", ""));
    for (const target of tools) {
      if (source === target) continue;
      const match = materials[source] && materials[target] &&
        materials[source].toUpperCase() === materials[target].toUpperCase();
      if (match || saved === target || !hasMaterials) {
        const suffix = hasMaterials && !match ? " (check material)" : "";
        select.add(new Option("T" + target + suffix, target));
      }
    }
    select.value = saved ?? "";
  });
  statusText.textContent = readOnly ? "This preset is read-only." :
    hasMaterials ? "" : "Check filament assignments before export.";
}
if (window.orca.onConfig) window.orca.onConfig(load);
else load(window.orca.getConfig());

form.onchange = () => { statusText.textContent = "Unsaved changes"; };
form.onsubmit = event => {
  event.preventDefault();
  const backups = {};
  for (const source of tools) {
    if (selects[source].value === "") continue;
    const target = Number(selects[source].value);
    if (Object.values(backups).includes(target)) {
      statusText.textContent = "T" + target + " can only back up one tool.";
      return;
    }
    backups[source] = target;
  }
  statusText.textContent = window.orca.onConfig ? "Saving…" : "";
  window.orca.saveConfig({backups});
};
</script></body></html>"""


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


def rewrite_gcode(path: Path, backups: dict[int, int], filament_type: str = "") -> None:
    """Validate the rules for this export before replacing the working file."""
    with path.open("r", encoding="utf-8", errors="surrogateescape", newline="") as f:
        text = f.read()
    if not text or text.startswith(("GCDE", "PK\x03\x04")) or "\0" in text[:4096]:
        raise ValueError("Expected a non-empty plain-text G-code file.")

    if backups:
        info = parse_gcode(text, filament_type)
        mapping = active_backups(info, backups)
        cleaned = info.cleaned_gcode
    else:
        mapping = {}
        cleaned = _remove_block(text)

    if not mapping:
        if cleaned != text:
            _atomic_write(path, cleaned)
        return

    newline = "\r\n" if "\r\n" in text[:4096] else "\n"
    block = build_spool_join_block(mapping, newline)

    first_tool = _TOOL_CMD_RE.search(cleaned)
    pos = first_tool.start() if first_tool else 0
    _atomic_write(path, cleaned[:pos] + block + cleaned[pos:])


def _remove_block(text: str) -> str:
    """Remove only a complete pair of markers on their own lines."""
    if BLOCK_BEGIN not in text and BLOCK_END not in text:
        return text
    markers = list(_BLOCK_MARKER_RE.finditer(text))
    if not markers:
        return text
    if [m[1] for m in markers] != [BLOCK_BEGIN, BLOCK_END]:
        raise ValueError("Incomplete or duplicate Spool Join block. Check the G-code.")
    begin, end = markers
    return text[:begin.start()] + text[end.end():]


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
# OrcaSlicer entry point
# ---------------------------------------------------------------------------


class SpoolJoin(orca.slicing.SlicingPipelineCapabilityBase):
    def get_name(self):
        return "Spool Join"

    def get_default_config(self):
        return {"backups": {}}

    def has_config_ui(self):
        return True

    def get_config_ui(self):
        try:
            raw = orca.host.preset_bundle().full_config_value("filament_type")
        except RuntimeError:
            # The global plugin settings can open before a project is ready.
            raw = None
        materials = json.dumps(parse_materials(raw or "")).replace("<", r"\u003c")
        return CONFIG_UI.replace("__MATERIALS__", materials)

    def execute(self, ctx):
        if ctx.step != orca.slicing.Step.psGCodePostProcess:
            return orca.ExecutionResult.skipped()

        try:
            backups = configured_backups(self.get_config())
            filament_type = ctx.config_value("filament_type") or ""
            rewrite_gcode(Path(ctx.gcode_path), backups, filament_type)
        except (OSError, RuntimeError, ValueError) as error:
            return orca.ExecutionResult.failure(
                orca.PluginResult.RecoverableError, str(error)
            )
        return orca.ExecutionResult.success()


@orca.plugin
class SpoolJoinPlugin(orca.base):
    def register_capabilities(self):
        orca.register_capability(SpoolJoin)
