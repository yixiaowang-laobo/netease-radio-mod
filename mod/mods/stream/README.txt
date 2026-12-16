VISE Layer 2 Streaming Overrides & Add-Ons (mods/stream/)
=========================================================
Drop individual RAGE9 streaming files (.zft, .zdr, .ztd, .zcd, .zdd, .zbn, .zmap, .ztyp, .zmt, etc.) directly into this folder (or any subfolder) to override stock streaming assets or register brand-new add-on assets without copying .rpf archives.

Examples:
  mods/stream/adder.zdr              -> overrides existing streaming drawable
  mods/stream/my_pack/custom.ztd     -> registers brand-new add-on texture dictionary

Notes:
- Subfolders are scanned recursively.
- README.txt, .txt, .md, and .ini files are ignored.
- Symlinks, '..' traversal, and paths longer than 250 bytes are rejected.
