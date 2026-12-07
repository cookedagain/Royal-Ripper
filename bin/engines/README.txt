Site engines go in this folder.

These are custom yt-dlp builds for specific sites (the app's "engines"), e.g.
  yt-dlp-modified.exe    - 10 (formerly 10 Play)
  yt-dlp-iView-beta.exe  - ABC iView

Royal Ripper no longer ships them inside the app download. On first run (and on
"Update RoyalRipper.bat") it downloads any that are missing from the URLs pinned in
ENGINE_DOWNLOADS at the top of royalripper.py, checking each one against a pinned
SHA-256 checksum before it is used.

If a download URL isn't set there yet, drop the engine's .exe in this folder yourself
and it will be picked up automatically (the site-to-engine list lives in engines.json
next to royalripper.py).
