# EchoDrop

EchoDrop is a local web interface for inspecting Echo360 recordings and downloading selected video/audio streams with `yt-dlp`.

## Run locally

1. Install `yt-dlp`:

   Windows:
   ```powershell
   py -3.12 -m pip install -U yt-dlp
   ```

   macOS/Linux:
   ```sh
   python3 -m pip install -U yt-dlp
   ```

   Install `ffmpeg` using your operating system's package manager as well.

2. (Optional) Configure EchoDrop. Defaults work out of the box; copy
   `config.toml.example` into your config directory to customise them:

   - Windows: `%LOCALAPPDATA%\EchoDrop\config.toml`
   - macOS/Linux: `~/.config/echodrop/config.toml`

3. Start the local server:

   Windows:
   ```powershell
   py -3.12 main.py
   ```

   macOS/Linux:
   ```sh
   python3 main.py
   ```

   Start the server with the same Python environment used to install `yt-dlp`.
   If `yt-dlp` is not on your `PATH`, provide its executable explicitly:

   ```sh
   ECHODROP_YT_DLP="$HOME/.local/bin/yt-dlp" python3 main.py
   ```

4. Open <http://127.0.0.1:8787/>.

EchoDrop reads the authenticated Brave Default profile automatically. On Windows the cookies come from `%LOCALAPPDATA%\BraveSoftware\Brave-Browser\User Data\Default\Network\Cookies`; on Linux from `~/.config/BraveSoftware` or the Flatpak profile under `~/.var/app/com.brave.Browser/config/BraveSoftware`. Keep the Echo360 login in Brave's Default profile and close Brave if cookie access is locked.

If Windows app-bound cookie encryption prevents Brave cookies from loading, click the authentication status in the top-right corner of EchoDrop and paste the `Cookie` request header from Brave DevTools. The header is stored locally in EchoDrop's Windows config directory and is sent only to Echo360 requests.

Paste a section URL such as `https://echo360.org.uk/section/<section-id>/home`. EchoDrop calls the authenticated syllabus endpoint once and lists only lessons with an available video media entry; scheduled lessons with no recorded media are omitted. Loading a section again replaces the previous list. Clicking a lecture then resolves its video/audio HLS streams, displays each source thumbnail and HLS filename (such as `s1_v` or `s2_av`), and downloads the selected streams into one MP4 with ffmpeg. Equivalent media URLs are normalized and shown only once; signed query parameters are retained for downloads. Output files are checked for valid audio/video streams before replacing any existing file.

The server binds to `127.0.0.1` by default. Override the port or download location with `ECHODROP_PORT` and `ECHODROP_DOWNLOAD_DIR`, or set `ip`, `port`, and `download_dir` in `config.toml`. Environment variables take precedence over `config.toml`.

Authentication data is stored in the user's local configuration directory and is not part of the repository. Do not commit cookies, `.env` files, downloaded media, or other local credentials.
