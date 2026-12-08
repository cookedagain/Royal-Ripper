Site engines go in this folder.

These are custom yt-dlp builds for specific sites (the app's "engines"), e.g.
  yt-dlp-modified.exe    - 10 (formerly 10 Play)
  yt-dlp-iView-beta.exe  - ABC iView

Since 1.2.2 none ships with the app and none is downloaded: standard yt-dlp
covers both sites. Any .exe you drop in here yourself is still picked up
automatically (the site-to-engine list lives in engines.json next to
royalripper.py).
