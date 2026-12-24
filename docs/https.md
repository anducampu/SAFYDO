# HTTPS for the web page

Settings → System → **HTTPS**, off by default. Encrypts the page, its controls and the web login's password.

## Use

1. Switch it on. The box makes its own certificate authority and a certificate for `<name>.local` and its address.
2. **Download certificate** and install it once on each phone or computer (steps per system are in the UI).
3. Open `https://<name>.local`.

Without step 2 the connection is encrypted too, but the browser warns, and you can't be sure it is really your box that answers.

- **Plain HTTP keeps working** next to it. With the web login on, browsers are sent to HTTPS before they are asked for the password.
- Not sent to HTTPS: the box itself, the certificate download, and the setup hotspot (a phone's sign-in window can't get past a certificate warning).
- Turning it off keeps the authority, so devices don't have to install a new one later.
- Logos and pictures that a website offers over plain HTTP only may not show on the HTTPS page (browsers block them). Logos stored on the box are not affected.
- Stream out and Icecast stay plain HTTP. Station sync between two boxes stays plain HTTP and, as before, doesn't work with the other box's web login on.
- Locked out? Over SSH: `sudo /opt/rpi-audio-player/scripts/web_tls.sh disable`

## How it works

`scripts/web_tls.sh` (`status | enable | disable | apply | refresh`), API `GET/PUT /api/https`, setting `https.enabled`, tests in `tests/test_web_tls.py`.

- Keys and certificates: `/var/lib/audio-player/tls/` (0700). They are not in a backup and never leave the box. nginx serves only the authority's certificate, at `/safydo-ca.crt`.
- `/etc/nginx/safydo-tls.conf` is included by the site when it exists: port 443, TLS 1.2 and 1.3, and the redirect.
- The authority may only sign `.local` names and private IPv4 addresses (critical name constraints), so a stolen key can't be used for websites on the internet. For another box or home name on your network it could.
- The certificate runs 397 days and is made again when the name or address changes, or 60 days before its end: `audio-player-tls.timer` (daily, only while HTTPS is on) and NetworkManager (`90-safydo-tls`) start the check.
- No HSTS and no permanent redirect on purpose: browsers would remember them and stay locked out after HTTPS is switched off.
- New authority (the box changed hands, or the card was copied): `disable`, delete `/var/lib/audio-player/tls`, `enable`, and install the new certificate on your devices.
