# Spool Join

Spool Join is a single-file OrcaSlicer plugin for the Prusa XL. Pick one
unused tool of the same material as a backup for each printing tool. On
G-code export or network upload, the plugin adds the `M864` commands that
tell the printer which tool to switch to when a spool runs out.

## Install and configure

Use OrcaSlicer 2.5.4 with Python plugin support.
OrcaSlicer supplies the Python runtime. There are no external dependencies.

1. If upgrading from the script, remove the old `python3 …/spool_join.py`
   command from **Process → Others → Post-processing Scripts**. The new file
   runs inside OrcaSlicer.
2. Open **Plugins**. From the **Install plugin** menu, choose **Install local
   plugin**, select [spool_join.py](spool_join.py), and enable **Spool Join**.
   Reinstall the file if upgrading from a version without the dock.
   The **Spool Join** panel opens beside the 3D view in **Prepare** and **Preview**.
3. Select a Prusa XL process preset. Turn on **Advanced** and add **Spool Join**
   under **Process → Others → Slicing Pipeline Plugin**. Save the process
   preset. Do this once per process preset. The panel shows **Inactive** when
   the current process omits Spool Join.
4. Assign the filaments for the XL tools, including the backups. In the dock,
   click **Refresh** if needed, choose the backups and click **Save defaults**.
   This updates every process that uses Spool Join without its own override.
5. Slice and export a plain-text G-code file. Check the exported file for the
   block below. The preview shows the slice before plugin processing.

## Using the dock

All tools start at **None**. Selections persist across exports. Review them
before exporting or uploading. There is no export dialog.

- Drag the [dock](https://github.com/OrcaSlicer/OrcaSlicer/wiki/host_ui)
  to another edge or float it. If you close it, open **Plugins** and run
  **Show Spool Join panel**.
- The panel updates when you select a preset or open a project. **Refresh**
  reloads the current materials and saved rules, discarding unsaved edits.
- **Process override** means the panel shows the process's rules read-only.
  To change or remove the override, go to **Process → Others → Plugin
  Configuration → Configure**, select **Spool Join** and save the process
  preset after editing. The plugin's **Config** tab still edits global defaults.

## Example

With PLA assigned to T0 and T3 and only T0 printing, choose T3 as the
backup for T0. The plugin inserts this block before the first tool selection.

```gcode
; --- spool-join begin ---
M864 R ; reset spool join
M864 J A1 B4 ; T0 -> T3
; --- spool-join end ---
```

[Prusa's M864 command](https://help.prusa3d.com/article/buddy-firmware-specific-g-code-commands_633112)
uses one-based tool numbers. The settings and comments use zero-based T0–T4.

## Export checks

- The panel shows material types from the current project. Verify that the
  physical spools match those assignments. The plugin does not query the printer.
- Each export checks the slice's `filament_type` setting, falling back to the
  G-code header. Types must match ignoring case. Tool selection commands
  determine usage. Comments and T255 parking are ignored. Without an explicit
  tool selection, T0 is assumed and the block goes at the start of the file.
- Rules for unused source tools are ignored. A backup cannot serve two tools.
  An active rule with a missing, mismatched or already printing backup stops
  export. Change the selection to **None** to print without that backup.
- Existing `M863` or `M864` commands outside the marked block also stop export
  when a rule would apply. Resolve the conflict before retrying.
- Processing the same file again replaces the marked block atomically.
  With no active rules, the plugin removes its own previous block and
  otherwise leaves the file unchanged.

## Development

The [OrcaSlicer plugin](https://github.com/OrcaSlicer/OrcaSlicer/wiki/plugin_development)
is contained in `spool_join.py`. Reinstall the file after editing it.
Run the unit tests with Python 3.12 or later from this directory.

```sh
python3 -B -m unittest -v
```

The tests supply a stand-in for the embedded `orca` module and use temporary
G-code files. No display or printer is required.
