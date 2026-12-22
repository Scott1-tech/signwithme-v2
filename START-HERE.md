# SignWithMe local release

## New Windows installation

1. Start Docker Desktop with Linux containers enabled.
2. Extract the entire ZIP. In the extracted folder, right-click **Start-SignWithMe.cmd** and choose **Run as administrator** the first time (a plain double-click works on later runs). The first run downloads dependencies and builds the app.
3. Open **http://localhost:3000** on this PC. The launcher also prints the address for the other office computers, **http://<this PC's IP>:3000**. The local administrator email and generated password are in the **SEED_ADMIN_EMAIL** and **SEED_ADMIN_PASSWORD** entries of the new **.env** file. Keep this file private and back it up with your data.

What the first run sets up so the office can use it:

- **.env** is created with random secrets, `FRONTEND_BIND=0.0.0.0`, `SHARE_BASE_URL` and `CORS_ORIGINS` set to this PC's office address, and `ALLOW_SELF_REGISTRATION=false` (the administrator creates every account). An existing **.env** is never changed.
- Run as administrator, it adds the Windows Firewall rule **SignWithMe 3000** (TCP 3000, Private and Domain networks only). Without administrator rights it prints a warning instead, and other PCs may not connect.
- If another PC still cannot connect: the network must be set to **Private** in Windows on this PC, and this PC's address must not have changed (the launcher warns when it has).

The launcher uses the Compose project name **signwithme-local**. To stop it, run `docker compose -p signwithme-local stop` in the same folder. Run the launcher again to restart.

## Backup

Run `powershell -ExecutionPolicy Bypass -File scripts\windows\backup.ps1` in the extracted folder. It writes **backups\<date-time>\** with the database (**contracts.dump**) and the stored files (**storage\**), keeps the newest 14, and writes **RESTORE.txt** next to them. Copy the folder to another disk. The **.env** file is deliberately not in the backup: keep it somewhere else.

## Existing installation

Use your existing Compose project name, environment file, and storage volumes when upgrading. Back up your database, document storage, and encryption key first. Follow the deployment instructions in **README.md** for that installation.

## Try the editor

Open an editable contract and select **Edit text**. Click a line and type: added words extend the line to the right and wrap only at the page margin. Enter, Esc or a click elsewhere keeps the edit; Undo takes it back. Nothing is saved on the server until you change something; **Apply changes** then saves a new version (the upload stays version 1).

Select **Find and replace**, enter exact text and a replacement, and choose **Find matches**. Select individual occurrences, then choose **Check replacements**. Review any fit or font messages before choosing **Add replacements to draft**. **Undo** reverses the batch in one step. **Apply changes** saves the draft as a new version.

The search is case-sensitive and covers editable PDF text. It skips scanned page images, annotations, and form values.
