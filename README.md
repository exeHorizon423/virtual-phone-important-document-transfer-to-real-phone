<div align="center">

```text
==================================
 VIRTUAL PHONE IMPORTANT DOCUMENT
      TRANSFER TO REAL PHONE
==================================
```

# Virtual Phone Important Document Transfer to Real Phone

**Move APKs and important files from a Google AI Studio Virtual Phone to your Real Phone.**
No Google Drive. No Telegram. No phone number.

![Platform](https://img.shields.io/badge/platform-Termux%20%7C%20Android-14d6c0?style=flat-square)
![Python](https://img.shields.io/badge/python-3.8%2B-14d6c0?style=flat-square)
![Backend](https://img.shields.io/badge/backend-Flask%20%2B%20SQLite-14d6c0?style=flat-square)
![License](https://img.shields.io/badge/license-MIT-14d6c0?style=flat-square)

[The problem](#the-problem) | [How it works](#how-it-works) | [What to install where](#what-to-install-where) | [Quick Link Handoff](#quick-link-handoff-open-the-app-on-the-virtual-phone) | [Zero cost](#zero-cost-no-hosting-to-buy) | [What you can send](#what-you-can-send) | [Install](#install) | [First run](#first-run) | [Admin console](#admin-console) | [Troubleshooting](#troubleshooting) | [Credits](#credits) | [License](#license)

</div>

---

## The problem

In **[Google AI Studio](https://aistudio.google.com)** you can open **Build**, create a **New app** by describing it in a prompt, and the app runs inside a **Virtual Phone** in your browser. Apps you built earlier are listed under **My apps**. The app is built, but it only lives in that virtual phone. You cannot easily get the APK, or any file, out of it and onto your own phone.

Sending the file through Google Drive, Telegram or WhatsApp is slow, needs sign-ins, and often a phone number.

**This project fixes that.** It is a small private web app that runs on your own Android phone and gives you a link. Open the link on the Virtual Phone, upload the file, open the same link on your Real Phone, download it. Done.
```
> The name says APK, but it is **not only for APKs**. It carries documents, text, photos and archives too.

> [!TIP]
> **You do not need to build a new app.** To transfer an app you made earlier, open **My apps** (it is listed under **New app**), select your app, and then follow the steps in [How it works](#how-it-works).

## How it works

```text
 +--------------------+     upload      +---------------------------+     download     +----------------+
 |   VIRTUAL PHONE    | --------------> |  YOUR REAL ANDROID PHONE  | ---------------> |   REAL PHONE   |
 | (Google AI Studio) |  Cloudflare     |  Termux + this app        |  same link, or   |  any browser   |
 +--------------------+  link           +---------------------------+  127.0.0.1       +----------------+
```

1. Run the app in **Termux** on your Real Phone (the phone that is the server).
2. It starts a web server and a free **Cloudflare Tunnel**, then prints one public link.
3. Open that link on the Virtual Phone and on the Real Phone. Register once, log in, transfer.

Everything stays on **your phone's storage**. There is no third-party cloud in the middle.

### Getting the APK out of the Virtual Phone

The Virtual Phone only shows your app, it does not hand you an APK. To turn the app into a real file:

1. Open your app in AI Studio. For an older app, choose it from **My apps**. You do **not** need to build a new app.
2. Ask for the app to be packaged as an **APK**, or use an APK tool such as **MT Manager** (or any APK extractor) inside the Virtual Phone to pull the APK out.
3. Open this tool's link on the Virtual Phone (see [Quick Link Handoff](#quick-link-handoff-open-the-app-on-the-virtual-phone)) and upload the **APK**.
4. Open the same link on your Real Phone, log in, download, install.

## What to install where

This is the most important thing to understand.

| Device | What you need | Its job |
|---|---|---|
| **Real Phone** (your own Android phone) | **Termux**, plus this project | Runs the **backend server**. It stores the files and also receives them. |
| **Virtual Phone** (Google AI Studio) | **Nothing to install** | Only opens the link in its browser and uploads the file. |

- **Download Termux on the REAL phone**, never on the Virtual Phone. The Virtual Phone only needs a browser.
- Get Termux from **[F-Droid](https://f-droid.org/packages/com.termux/)** or the **[GitHub releases](https://github.com/termux/termux-app/releases)**. The Google Play version is outdated and the install will fail. If you want the link copied to the clipboard automatically, install **Termux:API** from the same place you got Termux.
- The Real Phone must stay **switched on, connected to the internet, with Termux running** while you transfer. If it sleeps or Termux is closed, the link stops working.
- The **backend server is Termux**. It is not a website somewhere else. Your phone is the server.

### Download on the Real Phone without using internet data

The Real Phone is the server, so it can open its own site directly. On the Real Phone, open the **local address** that Termux prints, for example:

```text
http://127.0.0.1:8080
```

Log in with the same account. The download is then local, instant and uses **no mobile data**. Only the Virtual Phone needs the public Cloudflare link.

## Quick Link Handoff: open the app on the Virtual Phone

> [!IMPORTANT]
> ### &#128204; Why this is needed
> The Virtual Phone keyboard is separate from your Real Phone keyboard, so you cannot type or paste the Cloudflare link there. Save the link on **your own GitHub repository** from the Real Phone instead, then open it with one tap on the Virtual Phone.

> [!WARNING]
> **Do not log in to GitHub on the Virtual Phone.**
> You cannot paste your username, your link or anything else from the Real Phone into it, because the keyboards are separate. It is also unsafe to enter your GitHub password on a virtual phone.
> **Everything that needs your GitHub account is done on the Real Phone**, where you are the owner of the repository. The Virtual Phone only *opens* your public repository and needs no login.

> [!CAUTION]
> **Requirements**
> - A **GitHub account** and **one public repository of your own**. Any name works, and an empty repository is fine.
> - The repository must be **Public**, so the Virtual Phone can open it without logging in.
> - Remember your **profile name**. The repository name is a bonus (see below).
> - **Termux must keep running in the background** on the Real Phone, with the wake lock on. Run `termux-wake-lock` (the installer already does this) and turn off battery optimization for Termux. If Termux stops, the link stops working.

<details open>
<summary><b>Step-by-step guide</b></summary>

<br>

**Part 1. On your Real Phone: start the app and save the link**

| Step | Action |
|---|---|
| 1 | Start the app in Termux and wait for the link (`https://something.trycloudflare.com`) |
| 2 | Leave Termux **running in the background** with the wake lock on |
| 3 | Copy the link |
| 4 | Log in to GitHub **on the Real Phone** and open your repository's main page |
| 5 | Tap the **&#9881;** icon next to **About** (not the repository *Settings* tab) |
| 6 | In **Edit repository details**, tap the **Website** field. It says *Enter a valid URL* |
| 7 | Paste the full link, starting with `https://` |
| 8 | Tap **Save changes** |

<p align="center">
  <img src="edit-repository-details.png" width="340" alt="Edit repository details dialog with the Website field">
</p>

**Part 2. On the Virtual Phone: open the link and transfer**

| Step | Action |
|---|---|
| 1 | Open your profile page, `github.com/YOUR-PROFILE-NAME`, in the browser. No login needed |
| 2 | Tap the **Repositories** tab and open your repository |
| 3 | Tap the link shown under **About**. The transfer website opens |
| 4 | Create an account or log in on the transfer website (this is **not** your GitHub account) |
| 5 | Choose **Private Upload** (own password per file) or **Public Upload** (any logged-in user can download) |
| 6 | Select the file you want to transfer and upload it |

**Part 3. On the Real Phone: get the file**

Open `http://127.0.0.1:PORT` (the local address Termux prints) or the same public link, log in, and download. The local address is instant and uses no mobile data.

</details>

### &#128270; Forgot the repository name? Your profile name is enough

Every **public** repository is listed on its owner's profile page, and anyone can see that page **from any phone or browser without logging in**. So the Virtual Phone only needs your **profile name**. It then finds the repository by itself:

```text
github.com/YOUR-PROFILE-NAME  ->  Repositories  ->  your repository  ->  link under About
```

| Your profile name (examples) | Open this on the Virtual Phone |
|---|---|
| `rahul-dev` | `github.com/rahul-dev` |
| `anika2007` | `github.com/anika2007` |
| `sam_codes` | `github.com/sam_codes` |

If you know the repository name too, you can go straight to it, for example `github.com/rahul-dev/my-transfer-link`.

> [!NOTE]
> **The link changes.** Cloudflare makes a **new link every time** you start the app. Each session, repeat Part 1 steps 3 to 8: paste the new link in the **Website** field and tap **Save changes**. On a phone browser, if you cannot see the &#9881; icon, switch to **Desktop site**.

> [!WARNING]
> The **Website** field of a public repository is visible to everyone. Clear it when you finish, so nobody else can use your link.

## Zero cost: no hosting to buy

You do **not** need to buy a server, a domain, or any hosting.

| What | Cost |
|---|---|
| Backend server | **Free.** It is Flask running in Termux on your own phone. |
| Public link | **Free.** Cloudflare Quick Tunnel needs **no Cloudflare account** and no domain. |
| Storage | Your phone's own storage. Keep free space at least the size of the file plus 100 MB. |
| Database | SQLite, a single file inside `nexora_data`. Nothing to set up. |
| Internet | Only the normal Wi-Fi or mobile data you already pay for. |

Things to know:

- The public link is **new every time** you start the app.
- Quick tunnels are made for light personal use. Cloudflare gives **no uptime guarantee** for them.
- Upload speed depends on the Real Phone's internet connection, because files travel into your phone.
- Anyone who has the link can reach the login page and create an account. Share the link only with people you trust and stop the app when you are done.
- Only upload files you own or have permission to share, and only install APKs from sources you trust.

## What you can send

| Type | Extensions | Typical use |
|---|---|---|
| Android apps | `APK` | the app you built in AI Studio |
| Archives | `ZIP` `RAR` | projects, many files at once, whole folders |
| Documents | `PDF` `TXT` | notes, reports, source code, logs |
| Images | `PNG` `JPG` `JPEG` | screenshots, photos, assets |

- Up to **1 GB per file**.
- Have a folder? **Compress it into a ZIP first**, then upload the ZIP.
- Every upload is checked on the server: the file's real content must match its extension.

## Features

**Transfer**
- **Private upload:** every file gets its **own password**. Only people who know it can download.
- **Public upload:** any logged-in user can browse and download.
- **Fast parallel uploads:** files are cut into 4-8 MB parts, 4 parts at a time, with a real progress bar, live speed and **automatic retry** if the connection drops. Parts stay under Cloudflare's request limit.
- Low RAM use: files are streamed to disk and never loaded into memory.

**Accounts & friends**
- Register, log in, log out, change password, delete account.
- Unique usernames (not case-sensitive), strong password hashing.
- **Friends:** search users, open profiles, add or remove friends.
- **All accounts** list on the Friends page, so you can see everyone who has registered.

**Terminal experience (Termux)**
- Asks for a **custom port** (or the default one) on the first run.
- **Y/N question** for starting the Cloudflare tunnel.
- Waits until the public link really loads, with a **spinner**, then prints **only the link** (no big box), and copies it to the clipboard if Termux:API is installed.
- **Quiet live log:** every request is counted, but only real events are shown: new visitor, page opened, login, upload, download, delete.
- **Admin console** inside Termux: log in and delete any account.

**Security**
- PBKDF2-SHA256 password hashing, signed sessions, CSRF protection.
- Login and file-password **brute-force throttling**.
- Download links for private files are signed and expire in 5 minutes.
- Files are stored under random internal names, metadata in SQLite.
- Strict security headers and Content-Security-Policy.

## Install

Open **Termux on your Real Phone** and run these four lines:

```bash
pkg update -y && pkg install -y git
git clone https://github.com/exeHorizon423/virtual-phone-important-document-transfer-to-real-phone.git
cd virtual-phone-important-document-transfer-to-real-phone
bash install.sh
```

`install.sh` does everything in this order:

1. Asks for the **wake-lock** permission and turns it on, so the phone stays awake.
2. Updates Termux (`pkg update` and `pkg upgrade`).
3. Installs **Python**, `git`, `curl`, `cloudflared`, `tmux` and `termux-api`.
4. Installs **pip**.
5. Installs the pip packages: **flask** and **waitress**.
6. Makes sure the app file is in the folder, and offers to start it.

**Run it again later**

```bash
cd ~/virtual-phone-important-document-transfer-to-real-phone && python phone_transfer.py
```

**Update to the newest version**

```bash
cd ~/virtual-phone-important-document-transfer-to-real-phone && git pull
```

Your accounts and files are kept: they live in the `nexora_data` folder, which `git pull` never touches.

## First run

```text
  ==================================
   VIRTUAL PHONE IMPORTANT DOCUMENT
        TRANSFER TO REAL PHONE
  ==================================
        Developed by exeHorizon423

  Use a CUSTOM port?  (Y = custom port, N = default port 5000) [y/N]: y
  Enter port [8080]: 8080
  + Local server started   http://127.0.0.1:8080
    Data folder: .../nexora_data   |   Accounts: 0

  Start Cloudflare tunnel (public link)? [Y/n]: y
  | Getting your public link ready, please wait... 14s

https://something.trycloudflare.com
```

1. **Port:** answer `Y` and type any free port from 1024 up (for example `8080`), or `N` for the default `5000`. It is remembered, and on the next start you can keep it or pick a new one.
2. **Server** starts on that port.
3. **Tunnel:** answer `Y` and wait about 10-40 seconds. The link is printed only after it really opens, so you will not see "site can't be reached".
4. Open the link on **both phones**.

The link is **new every time** you start the app. Copy the new one each session.

Typed answers work in any case: `y`, `Y`, `n`, `N`.




Background requests and bot noise are counted but never printed. Failed logins are shown in red.

## Admin console

At the bottom of Termux you will see:

```text
  Type  1  + Enter = Admin console      |      Ctrl+C = stop the server
```

Type `1` and press Enter.

- **First time:** create the admin username and password (hidden while typing, stored as a hash).
- **After that:** log in with them. After five wrong tries it returns you to the main screen.
- You get a **numbered list of every account** with file count, size and join date.
- Type a number to **delete that account**. You confirm first. Its files are removed and it is logged out from the website immediately.
- `R` refreshes the list. `Q` leaves the console. The server keeps running.

Forgot the admin password? Open `nexora_data/config.json`, delete the `"admin"` part, and start again. You will be asked to create a new admin.

## Options

| Option | What it does |
|---|---|
| `--setup` | ask for the port again |
| `--port 9000` | use port 9000 and remember it |
| `--no-tunnel` | do not start Cloudflare (local only) |

**Environment variables:** `PORT`, `HOST`, `NEXORA_DATA` (data folder), `NO_TUNNEL=1`, `CREDIT_NAME`, `NO_COLOR=1`.

## Your data

Everything lives in the **`nexora_data`** folder next to `phone_transfer.py`:

| Item | Purpose |
|---|---|
| `nexora.db` | accounts, friends, file info |
| `files/` | uploaded files (random names) |
| `tmp/` | unfinished uploads (cleaned after 24 hours) |
| `secret.key` | signs the login sessions |
| `config.json` | saved port and the admin login (hashed) |

**Back it up** by copying that folder. It is listed in `.gitignore`, so it is never uploaded to GitHub. **Never share `secret.key`.**

If you start the app from a different folder and your old accounts seem to be missing, the app looks for an older `nexora_data` on your phone and offers to use it.

## Troubleshooting

| Problem | Fix |
|---|---|
| "Site can't be reached" | Wait for the spinner to finish. The link is only shown once it truly works. |
| `cloudflared is not installed` | `pkg install cloudflared -y`, then start again. |
| `Port ... is already in use` | Choose another port, or run `pkg install procps -y && pkill -f phone_transfer.py` to stop an old copy. |
| Server stops when the screen turns off | Run `termux-wake-lock` and turn off battery optimization for Termux. |
| Old accounts are missing | Start the app from the folder that has your old `nexora_data`, or accept the "Old accounts were found" question. |
| Link not copied to the clipboard | Install the **Termux:API** app (not only the package). |
| Upload says file type not allowed | Only `APK ZIP RAR PDF PNG JPG JPEG TXT` are supported. ZIP anything else. |

## Tips

- On the Real Phone, open the local address (`http://127.0.0.1:PORT`) instead of the public link. It is faster and uses no data.
- Keep Termux running in the background. Use `tmux` if you want it to survive closing the window.
- Use a strong, different password for every private file.
- The public link is open to anyone who has it. Share it only with people you trust, and stop the app when you are done.
.
