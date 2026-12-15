# Spool Join

OrcaSlicer post-processing script for Prusa XL spool join.  Before
exporting or sending G-code, a dialog shows each tool used in the
slice and lets you pick one backup tool of the same material type.
The script inserts `M864` commands so the printer automatically
continues with the backup when a spool runs out.

## Enable in OrcaSlicer

In **Process → Others → Post-processing scripts** (Advanced mode), add this
line, adjusting the absolute path if you move the checkout:

```text
/usr/bin/python3 /home/mr/_repos/spool-join/spool_join.py
```

Save the process preset.  OrcaSlicer supplies the temporary G-code path
as the last argument.

The Linux Flatpak `com.orcaslicer.OrcaSlicer` 2.5.3 includes Python 3
and GTK 4 via PyGObject.  Other installations need Python 3.10+,
PyGObject and GTK 4.

## Verification

1. Slice a multi-tool model with a Prusa XL profile.
2. Click **Export G-code**.  A dialog lists each used tool, its material
   (read from OrcaSlicer's filament assignments), and a backup dropdown.
   Only unused tools with the same material type (case-insensitive) appear.
3. Select a backup and click **Continue**.
4. Open the exported file and look for a block like:

```gcode
; --- spool-join begin ---
M864 R ; reset spool join
M864 J A1 B4 ; T0 -> T3
; --- spool-join end ---
```

   `M864` uses 1-based tool numbering (T0 → 1, T1 → 2, …) as documented
   in the [Prusa firmware command reference](https://help.prusa3d.com/article/buddy-firmware-specific-g-code-commands_633112).

5. Clicking **Continue** with no selections leaves the file unchanged.
   **Cancel** or closing the window aborts with a nonzero exit code.

For non-Bambu profiles the [post-processing hook](https://www.orcaslicer.com/wiki/print_settings/others/others_settings_post_processing_scripts)
also runs on network **Print** / **Send**, not only on file export.

## Limitations

- Material types come from OrcaSlicer assignments, not the physical printer.
  Verify that the slicer profile matches what is actually loaded.
- PrusaLink does not yet expose per-tool material data
  ([prusa3d/Prusa-Firmware-Buddy#4811](https://github.com/prusa3d/Prusa-Firmware-Buddy/issues/4811)),
  so querying the printer is not supported.
- Each used tool can have at most one backup.  The firmware supports
  chaining, but the dialog currently offers a single selection.
- Duplicate backup assignments (same backup for two sources) are rejected
  by the dialog.
- Existing `M864` or `M863` commands outside the marked block trigger a
  warning in the dialog.

## Development

Run tests from this directory (no display or printer needed):

```
python3 -B -m unittest -v
```

The script reads filament types from the `SLIC3R_FILAMENT_TYPE`
environment variable (semicolon-separated, set by OrcaSlicer) or falls
back to the `; filament_type = …` comment in the G-code header.  Used
tools are detected from `T<n>` commands, ignoring `T255` (parking) and
comments.  When no tool command appears in a single-filament file, `T0`
is assumed.

The spool-join block is inserted before the first tool-select command
and replaced atomically on repeat runs.  A temporary sibling file is
written first; the original is only replaced after the write succeeds.
