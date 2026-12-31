# mediamtx-installer: platform reference

The outside contracts this product depends on. Seeded 2026-10-31 (ops #371) from the repo, its notes and upstream sources.
No box names, addresses or credentials in this file.

**Status key**
- ✅ verified `<date>` `<where>`: proven on a real box or live service.
- 📖 source-checked `<date>`: read in the official source or docs, not run on a box.
- 📝 from our notes: recorded by an earlier session, not re-run for this file.
- ⚠️ drift or risk.

Where a doc and what we saw disagree, both are kept.

---

## 1. MediaMTX (upstream: https://github.com/bluenviron/mediamtx)

### 1.1 Release download (installer script and web editor "Upgrade MediaMTX")
- Latest version comes from `https://api.github.com/repos/bluenviron/mediamtx/releases/latest` (`tag_name`, form `vX.Y.Z`).
- Binary: `https://github.com/bluenviron/mediamtx/releases/download/vX.Y.Z/mediamtx_vX.Y.Z_linux_<arch>.tar.gz`,
  `<arch>` in `amd64`, `arm64`, `armv6`, `armv7`. A `checksums.sha256` is published beside them.
- 📖 source-checked 2026-10-31: asset names above match the v1.21.3 release.
- ⚠️ We install whatever is latest, unpinned. Each upstream release can change the API or HLS behaviour (see 1.3, 1.4).

### 1.2 Control API (v3)
- Default `apiAddress: :9997` upstream. Our installer writes `apiAddress: :9997`; the editor calls `http://localhost:9997`
  as user `any` with an empty password, which works because our config's first internal user is `any` limited to
  127.0.0.1/::1 with the `api` action.
- 📝 from our notes (CLAUDE.md): infra-TAK deployments run the API on **9898**, not 9997, and overlay LDAP auth onto the
  deployed editor. Deployed file is not the repo file.
- Endpoints the editor uses: `GET /v3/config/global/get`, `GET /v3/paths/list`, `GET /v3/paths/get/{name}`,
  `GET /v3/<kind>/list` and `POST /v3/<kind>/kick/{id}` for the publisher kinds.
- 📖 source-checked 2026-10-31: the first three are in `api/openapi.yaml` at v1.21.3, and in v1.19.3.
- ⚠️ **Publisher kinds were renamed upstream in v1.21.0.** The editor still uses `rtmpconns`, `rtmpsconns`, `rtspsessions`,
  `rtspssessions`, `srtconns`, `webrtcsessions` (`PUBLISHER_LISTS`). Upstream now documents `rtmp/conns`, `rtmps/conns`,
  `rtsp/sessions`, `rtsps/sessions`, `srt/conns`, `webrtc/sessions`. openapi at v1.20.0 and older has only the old names;
  at v1.21.0 and newer (checked v1.21.0, v1.21.1, v1.21.3) only the new ones. 📖 `internal/api/api.go` at v1.21.3 still registers the old paths as aliases
  (e.g. `/rtspsessions/list`), so it works today. If upstream drops the aliases, `kick_publishers()` skips every kind
  silently and a revoked Stream Key keeps streaming. Not seen failing on a box.

### 1.3 HLS session tracking, v1.18.0 and later
- First manifest request gets a `302` to `?cookieCheck=1` with a cookie. Without the cookie MediaMTX falls back to putting
  `?session=<uuid>` in variant manifest URLs. v1.17.x does not do this.
- ✅ verified 2026-12-28 (ops #2873) on a throwaway Rocky 9.9 box, MediaMTX v1.23.0: a first playlist request with no cookie gets the `302` to `?cookieCheck=1` also when it has no login and the path needs one. The `401` comes on the request after the redirect. A check for "needs a login" must follow the redirect and judge the last answer, not the first.
- Behind Caddy `handle_path /hls-proxy/*` the redirect `Location` lacks the `/hls-proxy` prefix and 404s. Fix is
  `header_down Location ^ /hls-proxy` in the `reverse_proxy` block; `handle_response` does not work there.
- MediaMTX has no base path, so a proxy that keeps a prefix (`/hls/cam1/`) asks for a stream called `hls/cam1`
  (404 `no stream is available on path 'hls/cam1'`). The same holds for WebRTC: the page loads for any name, but
  `POST /NAME/whep` looks for the path. The WebRTC page address is `/NAME/` (no `?stream=`), and the page redirects
  `/NAME` to `/NAME/` with a `Location` that starts with `/`. In the Rocky 9 Caddy block: `handle_path` cuts the prefix,
  `header_down Location ^/ /hls/` puts it back, and `@missing status 404` with `handle_response` plus
  `rewrite * {http.request.orig_uri}` tries the original path once more for HLS. The retry must match 401 as well as
  404: MediaMTX checks the HLS session cookie before it looks for the path, so a variant playlist of a stream called
  `hls/cam1` asked for as `cam1` gets 401 `session not found`. Do not retry WebRTC this way: the WHEP offer is a POST
  and the second try reached real MediaMTX with an empty body (`SetRemoteDescription called with no ice-ufrag`), even
  with `request_buffers` on both proxy lines. ✅ verified Mon Nov 30, 2026 with Caddy 2.11.9 and MediaMTX 1.21.4,
  HLS and WebRTC played in real Chrome (`tests/test_rocky_caddy_streams_ops1560.py`, ops #1560).
- Our share-link proxy must not keep cookies: `urllib.request.urlopen` (no cookie jar) works, `requests` (with or
  without `Session`) keeps them across the redirect chain and breaks the variant manifest. Shipped in v2.0.8.
- 📝 from our notes (`RELEASE-v2.0.5` to `v2.0.8`, `INFRA-TAK-CADDY-HLS-v1.18.md`). 📖 upstream API shape for `hls/muxers` and
  `hls/sessions` exists at v1.21.3. The cookie behaviour itself is not in upstream docs we could find; it was learned
  on boxes.
- **A cold Low-Latency muxer starts its playlist with `gap.mp4` placeholders, and MediaMTX answers 401 for them.** When a request
  creates the muxer (no reader for `hlsMuxerCloseAfter`, default 60 s, with `hlsAlwaysRemux: no`), the first playlist holds
  `#EXT-X-GAP` + `gap.mp4` lines for the slots that have no video yet (6 of 7 in the runs below). `gap.mp4` has no `?session=` in
  its URL, so MediaMTX answers `401 {"status":"error","error":"session not found"}`. Through the editor's share-link proxy that
  is `502 HTTP Error 401: Unauthorized`. A player skips a GAP line. The real parts and the real segment (their URLs carry
  `?session=`) answer 200 on the first request. A check that takes the first non-`#` line of a cold playlist as "the first
  segment" sees 401 again and again until the gap lines are gone from the playlist (the T&E saw the third try, about 6 s in): that
  is a test artifact, not a share-link fault. Take a line that has `?session=`, or the first `#EXT-X-PART`, instead.
  ✅ verified 2026-11-27 (ops #1432) on a throwaway Rocky 9.9 box (SELinux Enforcing), MediaMTX v1.21.4, editor v2.1.22-dev,
  upstream's default config (`hlsVariant: lowLatency`, `hlsAlwaysRemux: false`): after 75 s with no reader (journal: muxer
  destroyed, then created), real Chrome (hls.js, WebRTC off) played the share link 3 of 3 times, first frame at 3.8 s to 4.3 s,
  13 to 17 answers each with no error status, and it never asked for `gap.mp4`. A script on the same box got 401 for `gap.mp4`
  and 200 for the first part and the first real segment of one playlist.
- ⚠️ Why Ubuntu did not show it: 📖 the Ubuntu installer writes `hlsVariant: mpegts` and `hlsAlwaysRemux: yes` (the muxer never goes
  idle), and Rocky copies upstream's default config. Not run: Ubuntu with `hlsAlwaysRemux: no`, or the editor's LAN preset. We
  assume they behave like Rocky. Not run: the iOS native player or any player other than hls.js.

### 1.4 Config keys the editor reads and writes (`/usr/local/etc/mediamtx.yml`)
- 📖 source-checked 2026-10-31: `apiAddress`, `authMethod`, `authInternalUsers`, `authHTTPAddress`, `hlsVariant`,
  `rtspDemuxMpegts`, `srtPublishPassphrase`, `webrtcICEUDPMuxAddress` all exist in v1.21.3 `api/openapi.yaml`.
- Default listen ports upstream (`mediamtx.yml` v1.21.3): RTSP 8554, RTSPS 8322, RTMP 1935, RTMPS 1936, HLS 8888,
  WebRTC 8889 (media on UDP 8189), SRT 8890, API 9997. 📖 source-checked 2026-10-31.
- 📖 source-checked 2026-11-26 (ops #1316): `rtspDemuxMpegts` is in upstream `mediamtx.yml` from **v1.17.0** (absent in v1.16.3, present in v1.17.0 to v1.21.3). A MediaMTX older than that refuses the key as an unknown field and does not start, so the editor adds or saves it only when the installed binary is v1.17.0 or newer.
- 📖 source-checked 2026-12-11 (mediamtx-installer #127): `webrtcLocalTCPAddress` is in upstream `mediamtx.yml` from **v1.3.0** (v1.0.0 to v1.2.x call it `webrtcICETCPMuxAddress`). Upstream default is `''` (no TCP listener; "TCP is less efficient than UDP and introduces a progressive delay when network is congested"); v1.22.1 writes it `""`. The editor's "Also allow WebRTC over TCP" sets it to `:8189`, the same number as `webrtcLocalUDPAddress`, and refuses on a binary older than v1.3.0.
- MediaMTX hot-reloads its YAML, so config saves apply even when `systemctl restart` fails (infra-TAK boxes, see 3.2). 📝 from our notes.
- Fresh Rocky installs: MediaMTX's own default config has the API off. Our installer turns it on at `127.0.0.1:9997`. 📝 v2.1.9 release notes.

### 1.5 KLV (drone video metadata)
- KLV over RTSP needs GStreamer (`rtspclientsink`, `rtpklvpay`). FFmpeg cannot packetize KLV into RTP. SRT carries KLV natively through FFmpeg.
- 📝 from our notes (CLAUDE.md, `PLAN-v2.1.0-klv-to-cot.md`). Official GStreamer docs for `rtpklvpay` not yet linked here.
- MISB ST 0601 local set (what `klv-to-cot.py` reads): each item is a tag, a BER length and a value. Tags 128 and up are BER-OID, two bytes (`0x81 0x03` is tag 131), so a reader that takes every tag as one byte falls out of step on an ST 0601.19 stream. The set ends with tag 1: `01 02` plus a 16-bit checksum, a running sum over the whole packet (16-byte key and length included) up to the checksum, bytes at even offsets as the high byte. ⚠️ The MISB standard text is not linked here and was not read for this entry; the two rules below come from the PR author and were checked against data only.
- ✅ verified 2026-11-20 (ops #1011) on two public files: the Kitware KWIVER `h264_klv.ts` sample has 30 sets, tags up to 142, every checksum valid by the rule above (checked with a second, independent parser), longitude 128.426759. A reader with one-byte tags gives 1.39e23 degrees on every set. `config-editor/truck_60.ts` has 288 sets, tags up to 72, every checksum valid.
- ✅ verified 2026-11-20 on a throwaway Ubuntu 22.04 box with MediaMTX v1.21.4: an SRT source with KLV, added through the editor's External Source with KLV to CoT, starts the sidecar from `runOnReady`. The old reader sent 1.39e23 on every sample (130 of 130); the fixed reader sent 128.4235 to 128.4267 (129 of 129).
- A test publisher that copies a file with `ffmpeg -c copy -f mpegts` leaves data streams out unless you add `-map 0`: MediaMTX then shows one track (H264) and the sidecar's `ffmpeg -map 0:d` finds nothing. ✅ verified 2026-11-20 on the same box.
- ffmpeg 6.1.1 (Ubuntu 24.04, package `6.1.1-3ubuntu5`) hands over every KLV packet with the first 5 bytes of the ST 0601 key missing (`06 0e 2b 34 02`), so the data starts `0b 01 01 0e 01 03 01 01 00 00 00`. It happens when ffmpeg reads the `.ts` file directly, over SRT, and over RTSP (`-f data`), so it is in ffmpeg and not in MediaMTX. ffmpeg 4.4.2 (Ubuntu 22.04), 5.1.9 (Debian 12) and 7.1.1 / 7.1.5 (Ubuntu 25.10, Debian 13, same as Rocky 9) give the whole key. `klv-to-cot.py` finds the set by the last 11 bytes of the key and puts the 5 bytes back before it checks the checksum. ✅ verified 2026-11-23 on `ubuntu:24.04`, `ubuntu:22.04` and `debian:13` containers (real ffmpeg, real MediaMTX v1.21.4, SRT source with the Kitware `h264_klv.ts`): the old sidecar sent 0 samples on 24.04, the fixed one 191 in 25 s. ⚠️ Not checked: other 6.x ffmpeg builds (6.0, 6.1.x from other sources), so "6.1.1 only" is what was seen, not what is known. ops #1128.
- ✅ verified 2026-12-07 (ops #1869) with real MediaMTX v1.21.4 (`srtPublishPassphrase: "ab&c#d e%20f123"`) in `ubuntu:22.04` (ffmpeg 4.4.2), `ubuntu:24.04` (6.1.1), `debian:12` (5.1.9) and `debian:13` (7.1.6): **ffmpeg 4.4 to 6.1 do not URL-decode `passphrase=` or `streamid=` in an `srt://` URL; 7.1 does.** A raw `&`, `#` or space in the URL fails on all four (`failed to set option SRTO_PASSPHRASE`); a quoted one (`%26`) is refused by MediaMTX on the first three and accepted on 7.1. ffmpeg's own `-passphrase VALUE` option, placed before the output URL, works on all four and needs no quoting. `-streamid` is NOT usable the same way: ffmpeg's own per-stream `-streamid` option takes it, and the SRT stream id never leaves, so a stream id stays in the URL (a quoted colon, `publish%3Apath`, is refused on 4.4 to 6.1, so keep `:` and `/` as typed). Not tested: Rocky 9 itself (RPM Fusion ffmpeg 7.1.5 would not install in an arm64 container), so it is assumed to behave like 7.1.6.
- GStreamer's `rtspclientsink` picks the RTP payloader for AAC by element rank. `rtpmp4apay` (LATM, `MP4A-LATM`) and `rtpmp4gpay` (RFC 3640, `MPEG4-GENERIC`) both have rank secondary (128), and `rtpmp4apay` wins by name. MediaMTX v1.22.1 and v1.23.0 cannot read the StreamMuxConfig that `rtpmp4apay` writes: the far server shows the track as `MPEG-4 Audio LATM`, logs `unsupported frameLengthType 2` about every 2 seconds, its HLS muxer crashes and its recorder writes no file or one short file. Starting `gst-launch-1.0` with `GST_PLUGIN_FEATURE_RANK=rtpmp4apay:NONE` makes it use `rtpmp4gpay`: the track is `MPEG-4 Audio`, HLS and the recording play, KLV still goes (ffmpeg's RTSP muxer cannot carry KLV). The editor sets this for the RTSP remote push only (`gst_env(rfc3640_audio=True)`, ops #2833). ✅ verified 2026-12-28 on a throwaway Ubuntu 22.04 box (GStreamer 1.20.3, MediaMTX v1.23.0): 0 `frameLengthType` lines, HLS and the recording decode with no errors. ⚠️ Not checked: MediaMTX v1.22.1 with the fix, GStreamer 1.22+ (Rocky 9, Ubuntu 24.04) and ARM64.
- A payloader added by hand does not work around it on GStreamer 1.20.3: in `... ! avenc_aac ! rtpmp4gpay ! s.` the link fails (`could not link rtpmp4gpay0 to s`) because the `rtspclientsink` `sink_%u` pad accepts only raw media there, not `application/x-rtp`. Adding `aacparse` after `avenc_aac` does not help either (still LATM). ✅ verified 2026-12-28 on the same box.

### 1.6 MediaMTX v1.21.4 (released 2026-11-15; checked 2026-11-16, ops #818)
- ✅ verified 2026-11-16 on a throwaway Ubuntu 22.04 box and a throwaway Rocky 9.9 box (SELinux Enforcing), both x86_64, installer from `dev`:
  - A fresh install gets v1.21.4 (the installer reads `releases/latest`). The service, the web editor and the test stream pass.
  - The editor's Upgrade (v1.21.3 to v1.21.4), Rollback (back to v1.21.3) and Upgrade again all succeed over HTTP with a real sign-in. The binary keeps the `bin_t` SELinux label on Rocky and no AVC denial is logged.
  - RTSP, HLS and SRT work on both versions: RTSP read by a viewer with no password on the `teststream` path, HLS, and an SRT stream with a KLV data track (timestamps offset by 5000 s on purpose, since v1.21.4 stops rebasing MPEG-TS timestamps to zero) read back over SRT, RTSP and HLS with the KLV track intact.
  - A taken SRT UDP port (8890): the service exits at start and systemd retries every 5 s (`Restart=always`, `RestartUSec=5s`); it starts by itself once the port is free. Same as v1.21.3. A fatal UDP read error while running (the new gortsplib behaviour) was not forced on a box.
- ✅ verified 2026-11-16: v1.21.4 adds two config keys, `udpWriteBufferSize` and `srtMinLatency`. The Rocky installer copies upstream's default config, so a fresh Rocky install on v1.21.4 holds both, and v1.21.3 refuses them (`unknown field`). Rollback's unknown-field fixer removed both (`fields_removed` lists them) and v1.21.3 came back. The Ubuntu installer writes its own config with neither key.
- ✅ verified 2026-11-16 on a fleet box with CloudTAK (non-root console, editor Upgrade through the broker, v1.20.0 to v1.21.4, then Rollback to v1.20.0): a stream with KLV published to MediaMTX played through CloudTAK's video wall and marker lease both before and after the Upgrade, and after the Rollback (`video-check`: `VIDEO PASS`).
- 📖 source-checked 2026-11-16: `internal/api/api.go` at v1.21.4 still registers both the old (`/rtspsessions/list`) and the new (`/rtsp/sessions/list`) publisher paths, so the open risk in 1.2 is unchanged. ✅ verified on the Ubuntu box: both names answer 200, and a kick by the old name ends the publisher.
- 📖 Upstream v1.21.4 notes: RTSP-over-WebSocket messages are capped at 1 MiB (an unauthenticated client could make the server buffer without limit), request bodies with passwords and tokens are no longer written to the debug log, and the API redacts more secrets. No GHSA at release time.

### 1.7 Re-running the installers on a box that has MediaMTX (ops #1315)
Re-running an installer is how people update MediaMTX: the script fetches `releases/latest`, swaps the binary, keeps the configuration and restarts. All of this was seen on throwaway AWS boxes (Ubuntu 22.04, Ubuntu 24.04, Rocky 9.9 with SELinux Enforcing), each box built the way a customer's was: the old tag's own installer plus the MediaMTX release that was newest on that tag's date (the install script was told that version through a `curl` stand-in; the release tarballs are the real ones).
- ✅ verified 2026-11-26: a kept configuration with a key the newest MediaMTX does not know makes it exit at start (`ERR: json: unknown field "srtMinLatency"`) and systemd retries every 5 seconds. `systemctl restart` still returns 0, so the old installers printed "is running!" (Ubuntu) or "Installation Complete!" (Rocky) with MediaMTX down. Real case: a v1.21.4 box (its config holds `srtMinLatency` and `udpWriteBufferSize`) re-run while v1.21.3 was the newest: `dev` left the service in `activating (auto-restart)` under two success lines on both Ubuntu boxes and one on Rocky; the fixed installer printed the error and the log line, put the old binary and the config back byte for byte, exited 1, and a stream played.
- ✅ verified 2026-11-26: the service counts as running only after it has been `active` for 6 checks in a row (1 s apart, up to 25 s). One `is-active` right after the restart is not enough: a crashing MediaMTX is `active` for a moment between restarts. Tested with a fake binary that is active for one check and then dies (unit test), and with the real v1.21.3 above.
- ✅ verified 2026-11-26: the binary it replaces is kept as `/usr/local/bin/mediamtx.backup_<time>`, the same name the web editor's Upgrade and Rollback use (`mediamtx-upgrade-helper.sh` too).
- ✅ verified 2026-11-26: five customer starting points per platform, each built by the old tag's own installer on that day's MediaMTX (installer v1.0.0 + MediaMTX v1.16.1, v2.0.0 + v1.17.0, v2.0.9 + v1.19.0, v2.1.0 + v1.19.3, v2.1.14 + v1.21.3), then the fixed installer re-run over each: all succeeded on v1.21.4, the service stayed active, a stream published to the server was read back by a viewer with no password, the old binary was kept. The same re-runs with `dev` also succeeded; the differences are the MoQ findings below.
- ✅ verified 2026-11-26: **MoQ on old Ubuntu configs.** A config written by an Ubuntu installer older than the MoQ fix has no `moq:` key, and newer MediaMTX turns MoQ on when it is missing: the UDP port 8892 listens (`ss -lnup`). Not on at v1.16.1 and v1.17.0, on from v1.19.0. Seen on the installer v2.0.9 and v2.1.0 boxes (MediaMTX v1.19.0, v1.19.3) before any re-run, and on the v1.0.0, v2.0.0, v2.0.9 and v2.1.0 boxes after a `dev` re-run (v2.1.14's config already has `moq: no`). The fixed installer adds `moq: no` when the key is missing and the port closes. The installers' firewalls never open 8892, so it listens on the server only.
- ✅ verified 2026-11-26 on Rocky 9.9: installer v2.0.9 and v2.1.0 left upstream's `moq: true`. A value that is there is never changed by the fixed installer (a person may have chosen it); it prints a note with the one line that turns it off, and the port keeps listening. `dev` rewrote `true` and `yes` to `no`. Design choice put to the Tools lead (ops #1315).
- ✅ verified 2026-11-26 on Rocky 9.9 (SELinux Enforcing): the Rocky installers of v1.0.0, v2.0.0, v2.0.9 and v2.1.0 leave a box whose service never starts (`status=203/EXEC`, the binary keeps the temp folder's SELinux label; later installers run `restorecon`). A re-run of the fixed installer repairs it (0 AVC denials after the re-run).
- ✅ verified 2026-11-26: a run stopped at the config step (a `kill -9` at the first `sed -i` of the config; on Rocky the same, before the credentials step) left, with `dev`, a config under the real name: Ubuntu with the placeholder HLS viewer password `changeme` (the next run kept it and printed "Existing configuration kept"), Rocky with upstream's open config (no named user). With the fixed installers the config is written under `mediamtx.yml.new` and renamed when complete; the next run installs fresh (random 16 character HLS password on Ubuntu, the named user on Rocky).
- ✅ verified 2026-11-26: the web editor installer rebuilt the venv in place (`venv --clear`) and ran pip after. With PyPI unreachable (a `/etc/hosts` line for `pypi.org` and `files.pythonhosted.org`), `dev` left a venv with no Flask: after the next editor restart `import flask` failed, the service sat in `activating` and the login page gave no answer. The fixed installer builds `venv.new` beside the running one, checks it imports `flask, ruamel.yaml, requests, psutil`, then swaps (`venv` becomes `venv.prev`); on a pip failure the editor keeps running on its old packages and the script says "The web editor's current Python packages were not changed." The editor itself does the same at start (see 4, ops #1129), with the same folder names.
- ✅ verified 2026-11-26: a service file changed by hand (`User=mtxed`, `NoNewPrivileges=true`, `ProtectHome=true`) went back to `User=root` with `dev` on every re-run of the editor installer (seen on all three boxes). The fixed installers set only the lines they need (`ExecStart`, and `WorkingDirectory` for the editor) and keep the rest; the changed file is kept as `UNIT.backup_<time>` (systemd ignores that name). The editor ran as `mtxed` after the re-run and served the login page. ⚠️ The MediaMTX unit uses the same function but its hand-edited case was covered by unit tests only, not on a box.
- ✅ verified 2026-11-26: port 5000 closed by hand (ufw rule deleted, or the firewalld port removed) was opened again by every `dev` editor re-run. The fixed installer opens it only when the editor's service file did not exist yet (first install).
- ✅ verified 2026-11-26: an installed editor that says `v2.1.99` is not replaced by a checkout that says `v2.1.21-dev`; the script stops before it changes anything. `v2.1.21-dev` counts as older than `v2.1.21`. This protects against a future old checkout only: a script that is already old has no check.
- ✅ verified 2026-11-26, checked and found safe (no change): `pip install --require-hashes` stops on a changed hash (`THESE PACKAGES DO NOT MATCH THE HASHES`; every hash of the file was changed, because pip accepts any one hash listed for a package) and the running venv is untouched (Ubuntu 22.04, Rocky 9.9). The installers refuse a MediaMTX tarball whose SHA-256 does not match `checksums.sha256` (`Checksum mismatch ... Nothing was installed`, binary unchanged, Ubuntu 22.04 and Rocky 9.9). `mediamtx-upgrade-helper.sh install` refuses a file that is not an ELF binary (`not an ELF binary`, checked on both). The vendored `libgstrtspclientsink.so` for EL9 has the SHA-256 that `GST_RTSPSINK_SO_SHA256['9']` pins (`b1f4b5a5...c9c8518`, checked by hand; `tests/test_download_pins.py` fails if they drift). ⚠️ Not covered: the distribution GStreamer packages the Ubuntu installer installs with apt are not pinned (they come from Ubuntu's own repositories).
- ✅ verified 2026-11-27 (ops #1354): **the installer only moves forward.** `releases/latest` can be older than the MediaMTX a box already runs (a pre-release put there by hand, a release MediaMTX pulled). A v1.21.4 box with its own keys, told v1.21.3 is the newest, was moved BACK by the old script: v1.21.3 refused `srtMinLatency` and `udpWriteBufferSize`, the service crash-looped, and the script still printed its success lines (seen on Ubuntu 22.04 and Rocky 9.9). The installer now compares the installed version with the release and keeps a newer binary; an older, equal or unreadable version is replaced as before. Real dnf and apt also never move a newer installed Caddy back, and the Rocky Caddy script now skips dnf when Caddy is installed.
- Seen once, not explained: one fresh install of this branch on Ubuntu 22.04 stopped at "Failed to detect latest version" (the `releases/latest` call), and the same call answered 200 a minute later from the same box. The 60 an hour API limit per address is the likeliest cause but was not proven. The installers do not retry that call.

### 1.8 MediaMTX v1.22.0: viewer counts and stricter config (ops #1648)
- ✅ verified 2026-12-01 on a throwaway Ubuntu 22.04 box with a real MediaMTX v1.22.0 (installer from `dev`), two RTSP viewers on a published stream:
  - `GET /v3/paths/get/NAME` and `/v3/paths/list` send **both** `readerCount` (integer) and the deprecated `readers` list. `GET /v3/paths/readers/list?path=NAME` answers `{itemCount, pageCount, items: [{type, id}]}`; each viewer showed as `type: rtspSession`.
  - 📖 source-checked 2026-12-01 (v1.22.0 release notes and `api/openapi.yaml`): `readers` is marked `deprecated: true`, with no removal version given. `PathReaderType` is `hlsSession, rtmpConn, rtmpsConn, rtspConn, rtspSession, rtspsConn, rtspsSession, srtConn, webRTCSession, moqSession, hidden`. v1.21.x called the HLS reader `hlsMuxer`; the editor maps both to HLS. Not seen on a box: `hlsSession` itself (an HLS fetch on the test box answered 302 and gave no reader).
  - The editor (`path_reader_count`, `path_reader_items`) counts with `readerCount` and falls back to `readers`; it asks `readers/list` only when the answer has no `readers` list and there are viewers. ✅ verified on the box: with a proxy that removed every `readers` key, the old editor showed 0 viewers and the new one 2 (stream list and dashboard); on a real v1.21.4 (only `readers`) old and new editor both show 2.
  - ⚠️ TAK Video Restreamer (`app/api/streams.py`, upstream code pinned by infra-TAK) reads `readers` too. Not ours; check it at the next TVR pin move.
- ✅ verified 2026-12-01 on the same box, v1.22.0 refuses at start (the service would not come up): `sourceRedirect` or `fallback` with a user name, with or without a password (`RTSP redirect URLs must not contain a username or password`), and one whose scheme is not lowercase, `RTSP://` or `Rtsp://` (`RTSP redirect URLs must have a lowercase scheme`). A `fallback` that is a path (`/cam2`) or a plain `rtsp://` URL is accepted. A `source:` with `user:pass@` is accepted. An uppercase scheme in `source:` is refused in v1.22.0 with `unsupported source type`; that case is not checked by the editor. The editor's raw YAML save and validate now warn about the first two and still save, because older MediaMTX accepts them. A `sourceRedirect` set while `source` is not `redirect` is refused too (`'sourceRedirect' is useless when source is not 'redirect'`).

### 1.9 The `hlsviewer` read-only user (ops #2849)
- The web editor's Watch button on a direct (not proxied) address and the share-link page read this user from `authInternalUsers` in `mediamtx.yml` (`get_hlsviewer_credential`, served at `/api/hlsviewer-credential`). With no such user the page says "Viewer credential not loaded" and no player opens. The Ubuntu installer has always written it; the Rocky 9 installer did not until ops #2849.
- ✅ verified 2026-12-28 on a throwaway Rocky 9 box (fresh install from the ops #2849 branch, MediaMTX v1.23.0): the yml holds `hlsviewer` with a random 16-character password and only the `read` action; the editor answers `/api/hlsviewer-credential` 200 for an admin; in a real Chromium reached by the box's LAN address, Watch opens the player and the video plays (640x360, time moves). The same HLS address with no login answers 401.
- ✅ verified 2026-12-28 on the same box: MediaMTX lets `127.0.0.1` read with no login (the `any` user is limited to loopback), so an HLS check from the box itself proves nothing about the viewer login. Test through the box's LAN address.
- ⚠️ Rocky boxes installed before the fix keep their yml without `hlsviewer`: re-running the installer on a kept config does not edit it (see 1.7).

### 1.10 Trusted proxy lists (ops #2873)
- 📖 source-checked 2026-12-28 (upstream `main`; the v1.23.0 tag itself was not compared): the keys are `apiTrustedProxies`, `metricsTrustedProxies`, `pprofTrustedProxies`, `playbackTrustedProxies`, `hlsTrustedProxies` and `webrtcTrustedProxies` (also `rtsp`, `rtmp` and `moq`, which we do not set). Each is a list of IP addresses or CIDR ranges. The default, and a key that is not in the file, is an empty list.
- 📖 source-checked 2026-12-28: the HLS and WebRTC servers take the client address from `X-Forwarded-For` only when the request comes from an address in the list. With an empty list, a request that a reverse proxy on the same server passes on has the client address `127.0.0.1` or `::1`, and `authInternalUsers` entries that are limited to loopback apply to it. With the proxy in the list, the real client address is used for the `ips` check and sign-in.
- What we do: the Rocky 9 installer writes `127.0.0.1` and `::1` into the six lists of a new config (the Ubuntu installer writes only `127.0.0.1` into `hlsTrustedProxies`; its Caddy setup proxies only the web editor). The web editor adds them at start when no list holds an entry, or adds the missing names when every list in the file holds exactly these two (ops #3026). On Rocky 9 a config that is kept gets them when they are missing, and the Rocky Caddy setup checks them before it changes Caddy (shared block `mtx_trusted_proxies`; tests in `tests/test_rocky_kept_config_proxies_ops2873.py`). Entries an operator added stay. A list written over several lines in brackets is not changed; the scripts say so.
- The web editor talks to MediaMTX on `127.0.0.1` directly and sends no `X-Forwarded-For`, so MediaMTX still sees it as loopback.
- ⚠️ MediaMTX has no "check this config" command. The only proof that it accepts a changed file is that the service stays up after a restart; the scripts restore the backup when it does not.
- ✅ verified 2026-12-28 on a throwaway Rocky 9.9 box (SELinux Enforcing, MediaMTX v1.23.0, Caddy in front with our Rocky block, requests sent to the box's LAN address, not from a second machine): the two source-checked lines above hold on v1.23.0 for an HLS read, a WebRTC publish (WHIP) and a WebRTC read (WHEP). With `127.0.0.1` and `::1` in `hlsTrustedProxies` and `webrtcTrustedProxies`, a request through Caddy with no login gets `401` (HLS after the `302` of 1.3), and a request with a user's login works (HLS `200` with a playlist, WHIP `201`). RTSP on the box itself is not changed by the lists.
- ✅ verified 2026-12-28 on the same box: a config made by the v2.1.7 Rocky installer (MediaMTX v1.21.2, every list `[]`) gets only the six list lines changed by a re-run of the installer: same owner and mode, a backup in `mediamtx_backups/`, MediaMTX stays up, and a second run changes nothing. The Caddy setup alone does the same and restarts MediaMTX one time. With one list written over several lines, the Caddy setup exits 1 and changes nothing; the installer warns, names the setting and adds the other lists. A config made by the branch installer stays byte for byte the same.
- ✅ verified 2026-12-28 on the same box, signed in to the web editor through Caddy: Active Streams, Watch (WebRTC), a share link (page, HLS and WebRTC, with no login) and the recordings list give the same answers before and after the lists are added. So the line above about the editor holds on v1.23.0.
- ⚠️ The lists do not change `authInternalUsers`. A kept config that still has upstream's `any` user with no `ips` limit behaves as before; the installer prints its ANYONE warning for it (see 1.7).
- ✅ verified 2026-12-28 on the same box: the upstream `mediamtx.yml` of v1.21.2 (what the v2.1.7 installer leaves) has `api: false`, `apiAddress: :9997`, and writes the `authInternalUsers` items with a 2-space indent under the key (`  - user: any`), not at column 0. A test or script that edits that list must accept both. With `api: false` the editor's Active Streams is empty (the editor cannot reach port 9997); the installer prints a note for it on a kept config and does not turn the API on.

### 1.11 The open `any` user: who has it, and what the console does about it (ops #2883)
- Source: upstream's `mediamtx.yml` has an `any` user with no `ips` limit and the actions publish, read and playback. A box with that entry lets any machine that reaches the ports read and publish with no sign-in.
- Which boxes (read from the repo history, every release tag and infra-TAK's template, 2026-12-28): Rocky 9 installed by v1.0.0 to v2.1.7 keep upstream's file, because the script ran `sed` on text that file does not have, and the user and password typed at install were never saved. Rocky 9 installed by v2.1.8 or newer is closed, but a re-run of the script on an old box keeps the old file (see 1.7). Ubuntu is never open: only an `any` entry limited to localhost and one that reads `teststream`. infra-TAK writes the same safe entries.
- What we do: the console shows a red banner to admins on every tab when an `any` entry with no address limit can publish or read, was not switched on through the Public Access switch (no `PUBLIC` mark) and the admin has not pressed "Keep it open on purpose" (saved in `/opt/mediamtx-webeditor/open_any_user_note.json`). "Close it" makes a backup of `mediamtx.yml`, removes that entry, gives the localhost entry read, publish and playback, adds a read-only `hlsviewer` user (see 1.9) so Watch (HLS) keeps working, restarts MediaMTX, checks it runs, and puts the backup back if not. Nothing changes a user at install, at Update Now or on its own. The Rocky install and Caddy scripts only print a warning.
- ✅ verified 2026-12-29 on throwaway Rocky 9.9 x86 and Rocky 9.9 ARM64 boxes (SELinux Enforcing, MediaMTX v1.23.0, console from the ops #2883 branch on top of the ops #2873 code): after the real v2.1.7 installer, an outside caller with no sign-in read HLS and RTSP and published by WebRTC (WHIP) and RTSP. After "Close it" all four were refused (HTTP 401, or a failed RTSP call), a named user still read and published, and on the box a camera still published and a viewer still read. Active Streams, Watch (WebRTC), a share link (page, HLS, WebRTC), and the recordings list gave the same answers before and after. Rolling back by hand (the backup copied over the file) shows the banner again; "Close it" again works. "Keep it open" and the config survive a console restart and a reboot.
- ✅ verified 2026-12-29 on the same boxes behind Caddy (our Rocky block, test CA): the banner and "Close it" work through HTTPS, and after closing, a read and a publish with no sign-in through Caddy are refused.
- ✅ verified 2026-12-29 on the same boxes: the console at start and the Rocky installer on a kept config add only the `*TrustedProxies` lines (see 1.10) to the open file; the user lines stay identical.
- ✅ verified 2026-12-29 on throwaway Ubuntu 22.04 x86, Ubuntu 24.04 x86 and Ubuntu 22.04 ARM64 boxes (fresh install of the ops #2883 branch, MediaMTX v1.23.0): no `any` entry without an address or path limit, no banner, "Close it" answers "No open any user was found" and `mediamtx.yml` stays byte-identical, a camera on the box publishes and a viewer reads, and outside callers with no sign-in are refused for HLS, RTSP read, WebRTC publish and RTSP publish.

### 1.12 HLS file names inside a stream's folder
- 📖 source-checked 2026-12-28 (upstream `internal/servers/hls/http_server.go`, main branch; not yet seen on a box): the HLS server reads the last part of the address as a file only when it ends in `.m3u8`, `.ts`, `.mp4` or `.mp` (it reads `.mp` as `.mp4`). Any other address is a stream path: with no slash at the end it answers with a redirect to the same path plus `/`, and with the slash it answers with its own player page.
- So a path that has one more part after a stream name (`live/x`) is the stream `live/x`, not a file of `live`. An editor route that passes HLS through for one stream must allow only one file name with one of those endings (`WATCH_HLS_FILE_RE` in the editor).
- The editor's watch page (`/watch/<stream>`, standalone only) gets its video from the editor at `/watch-hls/<stream>/<file>`, which reads MediaMTX on `127.0.0.1` (see 1.3 for the `session` query and 1.9 for the loopback read).

---

## 2. Distribution and updates (GitHub)

- Main-channel boxes: `https://api.github.com/repos/takwerx/mediamtx-installer/releases/latest`, then pull
  `config-editor/mediamtx_config_editor.py` from the `main` raw URL. Dev-channel boxes pull from the `dev` raw URL.
  So **a push to `dev` deploys to dev-channel boxes, and a GitHub release deploys to main-channel boxes.**
- Unauthenticated GitHub API calls are limited per IP (60 an hour, https://docs.github.com/rest/using-the-rest-api/rate-limits-for-the-rest-api).
  ✅ verified 2026-10-31 from the worker Mac: two unauthenticated calls in a row returned `403 rate limit exceeded`. The editor sends a
  `User-Agent` and does not use a token, so many boxes behind one IP can fail the update check.
- When the API says 403, the newest tag is still readable without the API: `https://github.com/<repo>/releases/latest` answers
  `302` to `.../releases/tag/<tag>`, and `.../releases/download/<tag>/<file>` (including `checksums.sha256`) downloads with no API limit.
  ✅ verified 2026-11-24 on test12 while its address was at 60 of 60 API calls: the deployed v2.1.19 editor showed
  `HTTP Error 403: rate limit exceeded` on both Version Management checks, and the same checks with the fix answered from the redirect (ops #1214).
  The fix also reuses an answer for 10 minutes and keeps the last good one on disk (`/opt/mediamtx-webeditor/github_release_cache.json`).
  The release body and `published_at` are only in the API answer, so a redirect-only answer has none (it reuses the cached ones when the tag matches).
- The release notes users see in the editor are the GitHub release body (`body` field), so they must be user-facing.
  PR checks now verify the version file against the newest tag and the notes (`.github/ci/release_hygiene.py`).
- `CURRENT_VERSION` in the editor file is `vX.Y.Z` on main and `vX.Y.Z-dev` on dev (release skill, steps 3 and 7).
  Keep that line within the first 5,000 characters of the file: the rollback of v2.1.22 to v2.1.28 reads only that much of a
  backup, and answers `restored_version: "unknown"` when the line is further down (ops #2994, verified by unit test).

## 3. infra-TAK integration (sibling product, not ours to change here)

### 3.1 Layout
- Editor runs as the unprivileged console user (`takwerx`), not root, with no sudo.
- HLS is bound to loopback `127.0.0.1:8888` and served through Caddy at `/hls-proxy/`; port 8888 is firewalled.
- The LDAP login overlay lives beside the editor (`mediamtx_ldap_overlay.py`) and is copied from the running infra-TAK install
  directory, newest by mtime, never replacing a newer one. 📝 from our notes.
- infra-TAK keys its editor patch on the `_INFRATAK_SSE_HEARTBEAT` marker in the editor source; do not remove it.

### 3.2 Privilege bridge
- Root actions go through the infra-TAK broker, or the root-owned `/usr/local/sbin/mediamtx-upgrade-helper` plus sudoers
  rule `/etc/sudoers.d/mediamtx-webeditor`. Without either, Upgrade and Rollback refuse with a clear message; plain `sudo` fails.
- ✅ verified 2026-07-23 on the Rocky non-root fleet box (per `HANDOFF-2026-07-23-broker-upgrade.md`): MediaMTX
  v1.19.2 to v1.19.3 from the Versions page through the helper. Earlier editor builds failed there with `[Errno 13] Permission denied`.
- ⚠️ The helper must stay root-owned and not writable by the editor user, or the sudoers rule becomes full root.

### 3.3 infra-TAK edits the editor by text (ops #1501)
- infra-TAK rewrites the editor file by string match, on deploy, in its Patch button and in `ensure_overlay.py` at every start
  of the local editor. Each rewrite does nothing, with no error, when its text is not found. 📖 source-checked 2026-11-29 in infra-TAK `app.py`
  (`MEDIAMTX_ENSURE_OVERLAY_SCRIPT`, `run_mediamtx_deploy`, the remote deploy, `_mediamtx_editor_refresh`):
  - the first `port=5000`, only when `os.environ.get("PORT"` is nowhere in the file, becomes `port=int(os.environ.get("PORT", 5080))` (local) or `port=5080` (remote and Patch button);
  - every `host='0.0.0.0'` and `host="0.0.0.0"` becomes `127.0.0.1` (local start and Patch button; the remote deploy leaves the host);
  - every `9997` becomes `9898`;
  - the overlay goes in after the first line with `app = Flask(`, else before the first line with `app.run(`;
  - `_INFRATAK_SSE_HEARTBEAT` and `_MTX_PROBE_V2` are infra-TAK's "already patched" markers.
- So the editor's last line, `app.run(host='0.0.0.0', port=5000, debug=False)`, stays exactly as it is, and no other line may hold those strings.
  The settings file (`/etc/mediamtxmanager/config`, `WEB_IP` and `WEB_PORT`) overrides the listen call by wrapping it (`install_listen_override`),
  and a test counts the strings (`tests/test_settings_file_ops1501.py`).
- ⚠️ 📖 source-checked 2026-11-29, not run on a box: a remote MediaMTX host's unit has no `ensure_overlay` start step, so the editor's own Update
  brings back `port=5000`; and infra-TAK's Patch button seds the remote host to `127.0.0.1`, which the console's Caddy cannot reach. Reported to the infra-TAK lead.

## 4. OS and packages

- Supported installer: Ubuntu 22.04. Rocky/RHEL 9: the editor installs there and uses `dnf`, `firewalld` and SELinux
  (`restorecon`); the `rocky-9/` scripts are older and one memory note calls them abandoned. Both are kept: treat Rocky as
  editor-supported, installer scripts as not maintained. 📝 from our notes.
- Python for the editor's venv (ops #1030): the pinned urllib3 2.8.0 and requests 2.34.2 need Python 3.10 or newer. Ubuntu 22.04 has 3.10, 24.04 has 3.12. Rocky/RHEL 9's `python3` is 3.9, but its AppStream repo has `python3.12` and `python3.12-pip` (`dnf install python3.12 python3.12-pip`), and `python3.12 -m venv` works from that package alone. The editor's venv is built from `python3.12` there; the system `python3` stays 3.9 (dnf needs it). ✅ verified 2026-11-21 on throwaway AWS Rocky 9.9 and Rocky 9.8 (container) boxes: python3.12 3.12.16, venv from it holds Flask 3.1.3, urllib3 2.8.0, requests 2.34.2, psutil 7.2.2 (installed from the hashed pins); the service runs on `/usr/bin/python3.12`. Python 3.9 is not supported by the pins any more.
- A venv remembers its own folder in the first line of its scripts (`pip`) and in `pyvenv.cfg`. A venv built as `venv.new` and renamed to `venv` has `pip` scripts that point at `venv.new` until they are rewritten. The console's rebuild rewrites them. ✅ verified 2026-11-21 on Rocky 9.9: `venv/bin/pip --version` works after the swap.
- The console's Update replaces only the editor file and the KLV sidecar, never the venv (ops #1129). So the editor carries the pinned versions itself (`VENV_PINS`, kept equal to `requirements.txt` by a test) and, at start, builds a new venv beside the old one when any installed package differs, on any OS (Rocky 9 from `python3.12`, Ubuntu from the system `python3`). The new venv must hold exactly the pins before it replaces the old one; the old one stays as `venv.prev`. The rebuild reads `requirements.txt` from the update channel's branch (`main` or `dev`), so a release must be on that branch before boxes update. ✅ verified 2026-11-23 on throwaway AWS Ubuntu 22.04 (Python 3.10.12) and 24.04 (Python 3.12.3) boxes installed at v2.1.17: the dev editor without this change left urllib3 2.6.3, requests 2.32.5, certifi 2026.10.23; with it the rebuild took about 10 s and gave urllib3 2.8.0, requests 2.34.2, certifi 2026.11.20, one editor restart, MediaMTX not restarted.
- Caddy comes from Cloudsmith's apt repo (`https://dl.cloudsmith.io/public/caddy/stable/`), certificates from Let's Encrypt.
  📖 as written in `Ubuntu_22.04_Install_MediaMTX_Caddy.sh`; official install steps: https://caddyserver.com/docs/install#debian-ubuntu-raspbian
- Firewall: `ufw` where present, else `firewall-cmd` (runtime and permanent rule, no reload). SSH, 80, 443, 5000 and TAK ports are never closed by the editor.
- Browser player: hls.js is vendored and served from `/static/hls.min.js` so the console works air-gapped.

- After a Rollback across a pin bump, the older editor wrote a failed venv rebuild at every start (ops #1601, found in the v2.1.23 T&E). Cause: the rebuild builds the new venv from the `requirements.txt` on disk (the newer release's pins), then checks it against the running older editor's own `VENV_PINS`. The two differ, so the check fails each time (`the new venv failed its check: packages differ from the pins: charset-normalizer`). ✅ verified 2026-12-01 (ops #1601) on Ubuntu 22.04 x86 and ARM64, Ubuntu 24.04 and Rocky 9.9 (SELinux Enforcing), Rollback to v2.1.22 and v2.1.21: a WARNING `venv refresh failed, the old venv stays`, `venv_refresh.json` says `failed`, and the editor keeps working on the newer venv. MediaMTX is not touched and the stream and share links play. On Ubuntu 24.04 (Python 3.12) the message also holds a `FileNotFoundError ... '/opt/mediamtx-webeditor/-c'` line. The fix is in PR 101 and was not on `dev` when this file was written. ⚠️ Assumed, not tested: releases older than v2.1.21 behave the same across a pin bump.

## 5. Caddy (reverse proxy, HTTPS)
Official docs: https://caddyserver.com/docs/caddyfile/directives/handle_path, https://caddyserver.com/docs/caddyfile/directives/reverse_proxy, https://caddyserver.com/docs/caddyfile/concepts#placeholders.

- What each installer writes (read from the scripts on `dev` b71c024; only the block for the box's own domain is replaced, the old Caddyfile is backed up and put back when the new one does not validate, ops #1317):
  - **Ubuntu** (`Ubuntu_22.04_Install_MediaMTX_Caddy.sh`): one line, `reverse_proxy localhost:5000`, to the web editor. Caddy does not proxy any stream. Viewers reach HLS on port 8888 directly (see 7).
  - **Rocky 9** (`Rocky_9_Caddy_setup.sh`): `handle_path /hls/*` to `localhost:8888`, `handle_path /webrtc/*` to `localhost:8889`, `handle /metrics` to `localhost:9998`, and everything else to the editor (`localhost:<editor port>`, or a one-line default page when no editor is installed). The MediaMTX API (9997) is **not** proxied, on purpose (ops #1510).
- 📖 source-checked 2026-12-01: `handle_path` "implicitly uses `uri strip_prefix`", so the proxied request has no `/hls` or `/webrtc` in front. MediaMTX has no base path (1.3), so this strip is what makes `/hls/NAME/` play the stream called `NAME`.
- 📖 source-checked 2026-12-01: `header_down` changes a response header coming back from the backend and takes `<field> <regexp> <replacement>` (RE2). The Rocky block uses it as `header_down Location ^/ /hls/` to put the prefix back on MediaMTX's redirects (they start with `/`).
- 📖 source-checked 2026-12-01: `handle_response` takes a matcher on the response status, and the placeholder `{http.request.orig_uri}` (short form `{orig_uri}`) exists. The Rocky block uses both for the one retry of HLS on 401 or 404 (1.3). `request_buffers` is documented as buffering a request body before it goes upstream, and the page calls that "very inefficient". ⚠️ The docs page does not say what happens to a POST body when `handle_response` sends the request a second time. We saw it arrive empty on a real MediaMTX, which is why WebRTC has no retry (✅ verified Mon Nov 30, 2026, Caddy 2.11.9, ops #1560, see 1.3).
- A `reverse_proxy` that does not cut the prefix keeps it: `reverse_proxy /hls/* localhost:8888` asks MediaMTX for a stream called `hls/NAME` (404 `no stream is available on path 'hls/NAME'`), and `reverse_proxy /api/* localhost:9997` asks for `/api/v3/...`, which MediaMTX does not serve (404). ✅ verified (ops #1510) on a Rocky 9 box. This is why the block uses `handle_path` and why `/api/` is gone from the public name.
- A script run with `sudo` on Rocky does not find `mediamtx`: sudo's `secure_path` is `/sbin:/bin:/usr/sbin:/usr/bin`, with no `/usr/local/bin`, where our installer puts it, so `command -v mediamtx` fails and the script said "MediaMTX is not installed!". A plain root ssh shell on the fresh-install boxes has the same PATH. The Caddy script now looks for `/usr/local/bin/mediamtx` by path (PR 99, on `dev`). ✅ verified (ops #1510). Any box test of these scripts must `export PATH=/usr/local/sbin:/usr/local/bin:$PATH` first.
- When a Rocky box already has Caddy, the script skips `dnf` and a newer installed Caddy is never moved back (✅ verified 2026-11-27, ops #1354, see 1.7). Install source and certificates: see 4.
- Tests that read these blocks: `tests/test_caddy_setup_ops1317.py`, `tests/test_rocky_caddy_editor_ops1510.py`, `tests/test_rocky_caddy_streams_ops1560.py` (the last one plays the result in real Chrome).

## 6. systemd
Official docs: https://www.freedesktop.org/software/systemd/man/latest/systemd.service.html.

- Units we write: `mediamtx.service` (`Restart=always`, `RestartSec=5`, `User=root`; the same lines in the Ubuntu and the Rocky script) and the editor's `mediamtx-webeditor.service`. A re-run keeps what an operator changed in a unit and sets only the lines it needs (`ExecStart`, and `WorkingDirectory` for the editor); the old file is kept as `UNIT.backup_<time>`. ✅ verified 2026-11-26 (ops #1315, see 1.7).
- 📖 source-checked 2026-12-01: `RestartSec=` is "the time to sleep before restarting a service" (default 100 ms). We set 5 s. ✅ verified 2026-11-26 (1.6, 1.7): a MediaMTX that exits at start is retried every 5 s.
- 📖 source-checked 2026-12-01: for a `Type=simple` service the manager counts the unit as started right after the process is forked, and `systemctl start` "will report success even if the service's binary cannot be invoked successfully". Restart is stop then start. ⚠️ So `systemctl restart` returning 0 proves nothing about MediaMTX. ✅ verified 2026-11-26 (ops #1315): it returned 0 with MediaMTX crash-looping on an unknown config key, and the old installers printed their success lines. The installers now count the service as running only after 6 `is-active` checks in a row, 1 s apart (1.7).
- ⚠️ The fetched page did not hold the text of the `Restart=always` entry. What `always` does here (restart after any exit, not after a `systemctl stop`) is what we saw on boxes, not what we read.
- `status=203/EXEC` on a Rocky box means systemd could not run the binary. We saw it when the binary kept the temp folder's SELinux label (see 8).
- On infra-TAK boxes the editor's own `systemctl restart` can fail because it has no root (3.2); MediaMTX still hot-reloads its YAML (1.4).

## 7. Firewall (ufw on Ubuntu, firewalld on Rocky 9)
Official docs: https://manpages.ubuntu.com/manpages/jammy/man8/ufw.8.html, https://firewalld.org/documentation/man-pages/firewall-cmd.html.

- 📖 source-checked 2026-12-01 (ufw): `ufw allow 8554/tcp` with no direction opens incoming TCP 8554 only. `ufw --force enable` turns the firewall on and skips the prompt it would show over ssh. Enabling "may drop existing connections (eg ssh)", so the installer opens the box's real SSH port (read from `sshd_config`, default 22) in the same step.
- 📖 source-checked 2026-12-01 (firewalld): a change without `--permanent` is runtime only, and `--reload` throws away runtime-only changes. Our scripts add each port twice (runtime, then `--permanent`) and never reload. The script comments say a reload also drops outbound traffic and kills local multicast senders; that part is 📝 from the scripts, not something we re-ran.
- Ports the installers open (read from `dev` b71c024, not re-measured on a box for this file):
  - Ubuntu MediaMTX script: 8554/tcp (RTSP), 8322/tcp (RTSPS), 8888/tcp (HLS), 8890/udp (SRT), 8000/udp, 8001/udp, SSH. Ubuntu Caddy script: 80/tcp and 443/tcp.
  - Rocky MediaMTX script: 8554/tcp, 1935/tcp (RTMP), 8888/tcp, 8189/udp (WebRTC media), 8000/udp, 8001/udp, 8890/udp. Rocky Caddy script: 80/tcp and 443/tcp.
- ⚠️ The two lists differ: Ubuntu opens 8322/tcp and not 1935/tcp or 8189/udp, and Rocky the other way round. Whether a customer needs the missing ones depends on the protocols they use; not tested.
- Port 5000 (the editor) is opened by the editor installer only on a first install (✅ verified 2026-11-26, ops #1315, see 1.7). With Caddy in front, the Caddy scripts close it again (ops #1505, ops #1510). Port 9997 (API) is never opened.
- SSH, 80, 443, 5000 and TAK ports are never closed by the editor (see 4).

## 8. SELinux (Rocky 9)
Official docs: https://docs.redhat.com/en/documentation/red_hat_enterprise_linux/9/html/using_selinux/index (⚠️ not read for this file: our fetcher got HTTP 403 from that host on 2026-12-01, so nothing below is source-checked).

- What we do: after we put a binary or the config in place, we run `restorecon` on it (the installer scripts, and `mtx_selinux_relabel` in the editor's Upgrade and Rollback; tests in `tests/test_rollback_and_selinux.py`, ops #646). A binary moved in from a temp folder keeps the temp folder's label, and systemd then cannot run it.
- ✅ verified 2026-11-26 (ops #1315) on Rocky 9.9 with SELinux Enforcing: the Rocky installers of v1.0.0, v2.0.0, v2.0.9 and v2.1.0 leave a service that never starts (`status=203/EXEC`); a re-run of the fixed installer repairs it, with 0 AVC denials after the re-run.
- ✅ verified 2026-12-28 (ops #2873) on Rocky 9.9 with SELinux Enforcing: the v2.1.7 Rocky installer (MediaMTX v1.21.2) does the same: the binary and the config keep the `user_tmp_t` label and the service does not start (`status=203/EXEC`). `restorecon` on both, or a re-run of the current installer, repairs it.
- ✅ verified 2026-11-16 (ops #818) on Rocky 9.9 with SELinux Enforcing: the editor's Upgrade, Rollback and Upgrade again keep the `bin_t` label on the MediaMTX binary and log no AVC denial. ✅ verified 2026-12-01 (ops #1601): the Update, Rollback and forward again drill on Rocky 9.9 with SELinux Enforcing logged 0 AVC denials.
- ⚠️ Not covered anywhere in this file: SELinux booleans or custom policy. We set none. If a customer box needs one, that is a new contract and gets a new line here.

## 9. CloudTAK and the HLS share link
- What the editor gives out (read from the editor file on `dev` b71c024): a share link is `https://<host>/shared/<token>`, a player page. The page reads HLS from `/shared-hls/<token>/<stream>/index.m3u8`. The editor checks the token, the expiry and that the file is directly inside that stream's own folder (`share_hls_path_allowed`, so a link for `cam1` cannot open `cam10` or `live/drone1`), then fetches the file from MediaMTX with its own viewer credential and no cookie jar (see 1.3). A WHEP POST goes to `/shared/<token>/whep` or `/shared-whep/<token>`. A cold muxer answers 401 for `gap.mp4` and a player skips it (see 1.3).
- What CloudTAK does with MediaMTX, from our notes (📝 lessons from ops #472 and #737): CloudTAK's video lease returns only the lease row, and the HLS address is in the lease's `/metadata` at `protocols.hls.url`. That address belongs to the MediaMTX that infra-TAK deploys beside CloudTAK, not to a share link from this editor.
- ✅ verified 2026-11-16 (ops #818, see 1.6) on a fleet box with CloudTAK (non-root console): a stream with KLV played in CloudTAK's video wall and marker lease before and after an editor Upgrade of MediaMTX (v1.20.0 to v1.21.4) and after Rollback (`video-check`: `VIDEO PASS`).
- ⚠️ **Not proven: that CloudTAK itself loads a share link from this editor.** This repo holds no CloudTAK code and no test of it. The ops #1601 drill did not exercise CloudTAK (no CloudTAK on those boxes). The share link is a public, token-gated player for people outside CloudTAK. If we want CloudTAK on the share-link path, that is a new contract and needs a box test with a real CloudTAK, and its address and cookie behaviour written here.

## 10. Open items (not contracts yet)
- Link GStreamer's `rtpklvpay` and `rtspclientsink` docs and prove KLV-over-RTSP on a box.
- Prove the cookieCheck behaviour (1.3) against a current MediaMTX on a box and record the version. Partly done 2026-12-28: the `302` is proven on v1.23.0 (1.3); the `?session=<uuid>` fall-back is not.
- Decide whether to move the editor to the new publisher-kind API names (1.2) before upstream drops the aliases.
- Read the Red Hat SELinux docs (8) and the `Restart=` entry in the systemd man page (6) from another source, and replace the ⚠️ lines with 📖 ones.
- Decide whether the Ubuntu and Rocky firewall lists (7) should match, and prove on a box which ports each protocol needs.
- Prove or drop the CloudTAK share-link path (9) with a real CloudTAK on a box.
