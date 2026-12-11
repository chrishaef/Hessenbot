# etc Directory

Supporting files and resources for Hessenbot:

- **Custom Scripts**: Example or utility scripts (e.g. `custom_scheduler.template` for scheduled tasks).
- **Service template**: `mesh_bot.tmp` — used by `install.sh` (systemd `mesh_bot.service`).
- **Permissions**: `set-permissions.sh` — ownership for `data/` / `logs/` (Installer / `update.sh`).
- **Service helper**: `install_service.sh` — optional systemd install for the current user.
- **Statistics**: live Flask portal (`modules/web_dashboard.py` / `[webAdmin]`); legacy static HTML report generators were removed.

## db_admin.py

**Purpose:**  
Administrative tool for viewing BBS, DM, email/SMS pickle databases and optional checklist/inventory SQLite tables in `data/`.

**Usage:**

```sh
python etc/db_admin.py
```

**Note:**  
Read-only debugging tool; does not modify data.

## simulator.py

**Purpose:**  
`simulator.py` is a development and testing tool that simulates the behavior of the Mesh Bot in a controlled environment. It allows you to prototype and test handler functions without needing real hardware or a live mesh network.

**Usage:**  
Run this script from the command line to interactively test handler functions. You can input messages as if you were a mesh node, and see how your handler responds.

```sh
python etc/simulator.py
```

**What it does:**  
- Simulates node IDs, device IDs, and random GPS locations.
- Lets you specify which handler function to test (by setting `projectName`).
- Prompts for user input, passes it to the handler, and displays the response.
- Logs simulated message sending and handler output for review.
- Useful for rapid prototyping and debugging new features or message handlers.

**Note:**  
Edit the `projectName` variable to match the handler function you want to test. You can expand this script to test additional handlers or scenarios as needed.
