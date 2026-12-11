# etc Directory

Supporting files and resources for Hessenbot:

- **Custom Scripts**: Example or utility scripts (e.g. `custom_scheduler.template` for scheduled tasks).
- **Service template**: `mesh_bot.tmp` — used by `install.sh` (systemd `mesh_bot.service`).
- **Permissions**: `set-permissions.sh` — ownership for `data/` / `logs/` (Installer / `update.sh`).
- **Service helper**: `install_service.sh` — optional systemd install for the current user.
- **Data seeds**: `data/` — copied into project `data/` on install (`alert.txt`, news templates, …).
- **Statistics**: live Flask portal (`modules/web_dashboard.py` / `[webAdmin]`); legacy static HTML report generators were removed.
