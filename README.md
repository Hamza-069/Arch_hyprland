# Arch Hyprland Dotfiles

My personal [Arch Linux](https://archlinux.org/) + [Hyprland](https://hypr.land/) setup, including Hyprland, Waybar, Rofi, Kitty, SwayNC, Hyprlock, Fastfetch, Yazi, Neovim, mpv, and Fish/Zsh.

> **⚠️ This is not a universal Arch Linux installer.**
>
> These dotfiles are tailored to my hardware and workflow. They may contain personal paths, hardware-specific settings, and dependencies you don't have.
>
> **🚫 Do not run `install.sh`.** It is my personal installer, written for my machine only. It updates the system, installs a long list of packages, builds `spotify-adblock` from source, edits `/etc/systemd/logind.conf`, changes default MIME applications, and reloads Hyprland. Use it as a **reference for the package list** and install what you actually need yourself.
>
> **✅ Use `setup.sh` instead.** It only copies configs into `~/.config/` with automatic backups — it never installs packages and never touches system files. It still overwrites existing configs, so review the files first.

## 📑 Table of Contents

- [Installation](#-installation)
- [Shell Setup](#-shell-setup)
- [Fonts](#-fonts-optional)
- [Optional Extras](#️-optional-extras)
- [Showcase](#-showcase)
- [Keybindings](#️-keybindings)
- [Customization](#️-customization)
- [Feedback](#-feedback)
- [Credits](#-credits)

---

## 🚀 Installation

The repository has two scripts, and they do very different things:

- **`setup.sh`** — **recommended, and the only one meant for other people.** Deploys the configs to `~/.config/` with automatic backups.
- **`install.sh`** — **my personal installer. Do not run it.** Details in [step 3](#3-install-the-packages-you-need).

Follow the steps below in order.

### 1. Clone the repository

```bash
git clone https://github.com/Hamza-069/Arch_hyprland.git
cd Arch_hyprland
```

### 2. Review the configuration

Before applying anything, inspect the scripts and configs and adjust:

- Personal paths
- Usernames
- Hardware-specific settings
- Package dependencies
- Applications used by the configuration

### 3. Install the packages you need

> **🚫 `install.sh` is not for you. Do not run `./install.sh`.**
>
> It is hardcoded to my machine — my hardware, my AUR packages, my user account, and my default applications. Running it on your system would install dozens of packages you may not want, build `spotify-adblock` from source, patch `/etc/systemd/logind.conf`, and change your default applications.

Instead, open [`install.sh`](install.sh) and read the `OFFICIAL_PACKAGES` and `AUR_PACKAGES` arrays. They are a useful reference for what the configs expect, but install only what you need:

```bash
# Official repo packages — pick a subset, not the whole list
sudo pacman -S --needed hyprland waybar rofi kitty swaync hyprlock hyprpaper hypridle

# AUR packages (needs yay, paru, or another AUR helper)
yay -S --needed waybar-git clipvault rofi-calc peaclock

# Nerd Font — required by Waybar, Kitty, and Rofi
sudo pacman -S ttf-jetbrains-mono-nerd
```

The full list is long and specific to my workflow — treat it as inspiration, not a requirement.

### 4. Deploy the configs (recommended)

```bash
./setup.sh --list   # list configs and their status
./setup.sh          # pick configs from the checklist and deploy
```

`setup.sh` opens an interactive checklist of every directory in `config/`. Selected configs are copied into `~/.config/`, any existing config is backed up to `~/.config-backup/<timestamp>/`, and Hyprland is reloaded when the `hypr` config is selected and `hyprctl` is available. A log is written to `/tmp/arch_hyprland_setup.log`.

Checklist controls:

```text
up/down, k/j    Move
space / enter   Toggle selection (or activate Confirm all)
a / n           Select all / none
q / esc         Quit without changes
```

Select the **Confirm all** button at the bottom of the list to deploy the checked configs.

Supported options:

```text
--all        Deploy every config without the checklist
--list       List configs and their status, then exit
-h, --help   Show help
```

### Manual deployment

If you prefer to copy things yourself, back up what you are about to replace:

```bash
cp -r ~/.config/waybar ~/.config/waybar.backup
```

Then copy the configs you want:

```bash
cp -r config/hypr ~/.config/
cp -r config/waybar ~/.config/
cp -r config/kitty ~/.config/
```

Or, if you know the entire configuration is compatible with your system:

```bash
cp -r config/* ~/.config/
```

The included configs are:

```text
config/
├── clipvault/
├── fastfetch/
├── fish/
├── hypr/
├── kitty/
├── mpv/
├── nvim/
├── rofi/
├── swaync/
├── waybar/
├── yazi/
└── zsh/
```

To restart Waybar, Hyprpaper, and Hypridle after copying:

```bash
./config/hypr/scripts/reload.sh
```

> **⚠️ Do not blindly copy everything.** Some configurations depend on packages, hardware, or paths specific to my system.

---

## 🐚 Shell Setup

The shell configs live in `config/zsh/` and `config/fish/` and are deployed by `setup.sh`. Both shells are optional — pick one.

> `install_zsh.sh` is another personal helper: it hardcodes `~/Downloads/arch_hyprland`, expects `~/.config/zsh` to already exist, and runs `chsh`. Do not run it blindly — the manual steps below are safer.

### Zsh

```bash
sudo pacman -S zsh zsh-autosuggestions zsh-syntax-highlighting zsh-completions zsh-history-substring-search
./setup.sh          # select "zsh" from the checklist
echo 'source "$HOME/.config/zsh/.zshrc"' > ~/.zshrc
chsh -s /bin/zsh
```

This gives you Zsh with autosuggestions, syntax highlighting, completions, and history substring search, with `~/.zshrc` pointing at `~/.config/zsh/.zshrc`.

### Fish

```bash
sudo pacman -S fish
./setup.sh          # select "fish" from the checklist
chsh -s /usr/bin/fish
```

The Fish configuration is in `config/fish/` and is deployed by `setup.sh`.

> Both shells run `chsh` and change your login shell. Log out and back in (or reboot) afterwards.

---

## 🔤 Fonts (optional)

Install the Nerd Fonts used by the configs yourself (for example `sudo pacman -S ttf-jetbrains-mono-nerd`). My Hyprlock setup also uses Apple's SF Pro, which can be installed separately:

```bash
./install_apple-font.sh
```

This downloads SF Pro from Apple and installs it to `~/.local/share/fonts`. It requires `7z` (`sudo pacman -S 7zip`).

---

## 🗂️ Optional Extras

The `etc/` directory contains files that are **not** deployed by `setup.sh`:

- `etc/environment` — Qt theme environment variable (`QT_QPA_PLATFORMTHEME=qt6ct`); copy it to `/etc/environment`
- `etc/Audio Presets/` — EasyEffects presets
- `etc/sweather.py` — weather CLI used by the Waybar weather module; place it in your `PATH` (for example `~/.local/bin`)
- `etc/lyricsync.py` — terminal lyrics synchronization tool (uses the AI keys managed by `ai_api.sh`)
- `etc/spotify-save.py` — saves Spotify playlists, albums, artists and single tracks as tagged FLAC archives from Tidal via Flacora's installed Nereus extension at the highest available quality (Hi-Res 24-bit preferred, CD lossless fallback; Odesli link resolution with Tidal search fallback), AAC 256 kbps .m4a transcoded from that lossless download with `--format aac`, or legacy YouTube Music/spotdl Opus with `--format opus`, with matching metadata and cover art; artist archives collapse duplicate recordings across releases by default (`--keep-duplicates` keeps every release track); place it in your `PATH` (for example symlink it to `~/.local/bin/spotify-save`)
- `etc/.peaclock/config` — peaclock configuration; copy it to `~/.peaclock/config`
- `etc/Github_setup.txt` — my personal SSH/Git setup notes, not a template to follow

Also in the repository root, `ai_api.sh` stores AI provider API keys in `~/.config/ai_api.env` (mode `600`) for the OCR and lyrics tools:

```bash
./ai_api.sh                  # add or replace a key
./ai_api.sh --list           # show saved keys (masked)
./ai_api.sh --switch groq    # change the active provider
```

> The Waybar weather module uses a hardcoded location in `config/waybar/weather.sh`. Change it to your own city.

---

## 📸 Showcase

Here are some parts of my setup.

### Waybar

<img width="1366" height="35" alt="Waybar" src="https://github.com/user-attachments/assets/9302afbe-ef15-491e-9fef-8b9db7899f3c" />

<img width="1366" height="37" alt="Waybar" src="https://github.com/user-attachments/assets/d29143b4-d543-4800-b85f-80090eeba7cb" />

<img width="1366" height="38" alt="Waybar" src="https://github.com/user-attachments/assets/78c0b252-d23e-489b-8f77-adcc378d0581" />

### 🎵 Media Player

A custom media player integrated directly into Waybar:

<img width="1280" height="269" alt="Media Player" src="https://github.com/user-attachments/assets/1b0dc46c-9c5a-4616-b715-a79003a9931c" />

> *The GIF preview may appear a little slow on GitHub.*

### 🚀 Fastfetch

My customized Fastfetch setup:

<img width="754" height="394" alt="Fastfetch" src="https://github.com/user-attachments/assets/0018d127-0cf4-42e8-a388-41b69302ec68" />

### 🔎 Rofi

My customized Rofi launcher:

<img width="605" height="369" alt="Rofi" src="https://github.com/user-attachments/assets/accb27d3-08af-434d-8334-cdc41c4347ed" />

### Powermenu (Rofi)

<img width="978" height="334" alt="Powermenu" src="https://github.com/user-attachments/assets/39d9b660-76d1-46dc-924e-d5ea36e70dc1" />

### Hyprlock

My customized Hyprlock:

<img width="598" height="400" alt="Hyprlock" src="https://github.com/user-attachments/assets/f0103005-1dd1-4aa0-83b7-d81582483f00" />

### Theme Selector

<img width="612" height="369" alt="Theme Selector" src="https://github.com/user-attachments/assets/d5cc78e6-a8fc-4824-b8ee-546a182d09c5" />

> ⚠️ Check the script before using it:
>
> ```bash
> ./config/hypr/scripts/theme-selector.sh
> ```

---

## ⌨️ Keybindings

Here are some of the main keyboard shortcuts in my Hyprland setup:

| Shortcut | Action |
| --- | --- |
| `SUPER + Q` | Open terminal (Kitty) |
| `SUPER + D` | Open file manager (Dolphin) |
| `SUPER + E` | Open Yazi in Kitty |
| `SUPER + X` | Open Neovim in Kitty |
| `SUPER + B` | Open browser (Firefox) |
| `SUPER + R` | Open application launcher (Rofi) |
| `SUPER + C` | Open calculator (Rofi) |
| `SUPER + V` | Open clipboard history |
| `SUPER + W` | Close active window |
| `SUPER + F` | Toggle floating and center the window |
| `SUPER + P` | Pin a floating window |
| `Fullscreen` key | Toggle fullscreen |
| `SUPER + M` | Open Spotify |
| `SUPER + Space` | Play / pause Spotify |
| `SUPER + L` | Lock the screen |
| `SUPER + SHIFT + M` | Exit Hyprland |
| `SUPER + 1–9 / 0` | Switch workspace |
| `SUPER + SHIFT + 1–9 / 0` | Move window to workspace |
| `SUPER + Arrow Keys` | Move focus |
| `SUPER + SHIFT + Arrow Keys` | Move window |
| `SUPER + Mouse Drag` | Move window |
| `SUPER + Right Mouse Drag` | Resize window |
| `SUPER + S` | Toggle scratchpad |
| `SUPER + SHIFT + S` | Move window to scratchpad |
| `SUPER + T` | Open theme selector |
| `SUPER + SHIFT + T` | Open wallpaper selector |
| `SUPER + SHIFT + R` | Reload Waybar, Hyprpaper, and Hypridle |
| `SUPER + J` | Toggle split (dwindle layout) |
| `SUPER + SHIFT + J` | Rotate split (dwindle layout) |

> **Note:** Shortcuts may change as the configuration evolves. Check [`config/hypr/mods/binds.lua`](https://github.com/Hamza-069/Arch_hyprland/blob/main/config/hypr/mods/binds.lua) for the latest keybindings.

---

## 🛠️ Customization

Feel free to take inspiration from anything in this repository. You don't need to use the entire setup — copy individual configurations and adapt them to your own workflow.

```text
config/
├── clipvault/
├── fastfetch/
├── fish/
├── hypr/
├── kitty/
├── mpv/
├── nvim/
├── rofi/
├── swaync/
├── waybar/
├── yazi/
└── zsh/
```

Take what you like, change what you don't, and make it your own.

---

## 💬 Feedback

Suggestions, improvements, and ideas are welcome!

If you find something that could be improved, feel free to [open an issue](https://github.com/Hamza-069/Arch_hyprland/issues).

---

## 🙏 Credits

- **Rofi configuration:** [Aditya Shakya (adi1090x)](https://github.com/adi1090x/rofi) — thank you for the inspiration and work!

<p align="center">
  Made with ❤️ and way too much time spent tweaking configs.
</p>
