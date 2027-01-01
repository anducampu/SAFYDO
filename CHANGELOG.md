# What's new

Newest first. The heading is the content of `VERSION`; Settings → System → Software update shows what is new since the version on the box.

## 2027.01.01.2

- The page loads faster the first time: about a third less to download, Settings follows in the background
- Less work for the box while a page is open, and with USB or HDMI sound or station sync on
- A new installation on a Pi Zero 2W keeps the onboard WiFi driver loaded with its radio blocked, as on the 3 A+: Bluetooth resets became rarer
- AirPlay and Spotify: switching a receiver off right after switching it on always ends it
- Song history: no wrong start time for a song that was playing while the box got the time from the network
- The speaker's level set in Sound Processing right after it connected stays

## 2027.01.01

- The main volume slider stays where you put it. It used to jump back to the old level for a moment before the new one showed

## 2026.12.27.5

- Now playing: the title uses the full width of the panel, with the icons on the line above it

## 2026.12.27.4

- Play from a phone: the box can receive AirPlay (iPhone, iPad, Mac) and Spotify Connect (needs Spotify Premium). Off by default, each with its own switch in Settings → General → Modules; the receiver is installed when you first switch it on. A phone can turn itself down, but never louder than the box is set
- Song history: titles that end in the station's name and website are noted without them

## 2026.12.27.3

- Song history: a new Songs panel lists what the radio played, with time and station. Tap the heart, there or next to the title that is playing, to keep a song on the Liked list. On by default; switch it off in Settings → General → Modules
- A Bluetooth speaker that reconnects gets your volume back. Some speakers come back at a level of their own, and SAFYDO took that for someone pressing the speaker's buttons, so the music could return much louder

## 2026.12.27.2

- Choosing another speaker no longer ends with an error when that speaker connects by itself a few seconds later
- With two speakers connected, the page names the one the sound goes to. The other one is let go when the speaker you chose arrives late

## 2026.12.27

- Song titles of radio stations change with the song again when rewind is switched off (Settings → General): the first title used to stay for as long as the station played. This had been so since 2026.12.24.10

## 2026.12.25

A version for stability: the whole code was gone through, and every fault found got a fix and a test.

- A station that loses its connection for longer (the router starts again) comes back by itself, and so does the last station after a power cut when the internet is slower than the box
- An alarm whose station goes off the air moves on to the backup or the chime, instead of falling silent
- After Stop, or when the sleep timer has ended the music, a speaker that reconnects no longer starts it again, and neither does a restart of the box or a power cut. Stop also works while a speaker is still being connected
- Recording works for AAC stations too, about a third of the usual list: the Record button used to end with "End of file" and no recording
- After a crash of the player the music goes on by itself, a file at the same place
- Recording: Stop and a change of station no longer wait up to 25 seconds, a long pause ends the recording instead of leaving a hole in it, and a change of the box's clock doesn't end it
- Scheduled recording: a USB drive that turns read-only no longer costs the rest of the show, and plugging in another drive doesn't forget an unfinished recording
- Stream out: listeners always get the source that plays now, a file goes on from the right place after a change of settings, and the original comes back after a break in the connection
- Outputs that come and go while the player is busy no longer leave a wrong volume or balance
- A wired address nobody confirmed is undone after a restart too
- The setup hotspot is cleaned up when its WiFi adapter was pulled out
- USB drives with a start partition in front (formatted on a Mac, for example) are read
- An installation or update cut off by a power failure can be finished by the next one, and settings changed meanwhile are kept
- The page reconnects at once after the connection was lost for a while

## 2026.12.24.13

- HTTPS (Settings → System), off by default: encrypts the page and the web login's password. The box makes its own certificate; install it once on each phone or computer and the browser shows no warning
- With the web login and HTTPS both on, browsers are sent to HTTPS before they ask for the password. Plain HTTP keeps working otherwise

## 2026.12.24.12

- YouTube links no longer fail now and then: YouTube sometimes hands out an address that doesn't work ("403 Forbidden"), and SAFYDO now notices and asks for another one
- The installer no longer installs a Node.js version that the YouTube reader can't use

## 2026.12.24.11

- README: what SAFYDO has become, with a list of every supported add-on board and device, and new pictures. Nothing changes on the box

## 2026.12.24.10

- Live rewind can be switched off: Off no longer goes back to 10 minutes
- A volume of 0 stays 0 after a restart of the player or a change of output, instead of coming back at 60 or 80 %

## 2026.12.24.9

- Stream out: the Icecast on the box runs only while Stream out is on and set to use it, also after restoring a backup

## 2026.12.24.8

- Stream out: a station that sends no song title is announced by its name, never by a part of its address

## 2026.12.24.7

- Stream out (Settings): sends what plays (stations, FM, files, web links, live inputs) to players on the network, to an Icecast on the box, or to another Icecast server
- MP3, Opus, AAC, HE-AAC, HE-AAC v2, Ogg Vorbis or FLAC, or Auto: the source's original, without encoding again. In Auto the stream changes codec with the source, at the same address

## 2026.12.24.6

- README: a current picture of Settings, Recording, with the folder on the USB drive. Nothing changes on the box

## 2026.12.24.5

- A recording on a USB drive is written out every 5 seconds, so pulling the drive loses only the last few seconds
- A recording started right after another one, or going on after the drive was pulled, no longer stays empty
- Sound Processing no longer keeps showing "Broken pipe" after the player restarted

## 2026.12.24.4

- Recordings can go to a folder of your choice on a USB stick or SSD. Without a drive they go to the main drive, and a recording goes on there if the drive is pulled
- Warnings: an icon beside Live when the processor, its temperature, the memory or the room on the main drive passes a limit, with the features that use the most. Limits in Settings, System
- The warnings can go out over MQTT, and show in Home Assistant

## 2026.12.24.3

- Sound Processing: an HDMI screen has its own delay, beside the ones for the other wired outputs and Bluetooth, since a screen takes its time with the sound. It is there without a Bluetooth speaker too
- The delays move in steps of 5 ms, with - and + buttons, and the sliders start at the lowest delay the box can do
- Several wired outputs, HDMI included, keep the difference you set within about 1 ms

## 2026.12.24.2

- LCD plate, the Codec Zero's button and MQTT: Play on a file or recording that has ended starts it over, as the web page does
- LCD plate: the display says "One moment..." while Select is still connecting a speaker, and gives the whole reason when that fails

## 2026.12.24

- HDMI screen: an update or a restart of the player no longer blacks it out or cuts its sound
- HDMI screen: shows the song text of FM stations as it changes, the station's colour logo instead of its e-paper one, and no progress bar for a live input
- HDMI screen: a screen that is slow to describe itself no longer loses its sound, 1080p and 720p can be chosen for one that never does, and unusual sizes such as 1024 x 600 ask for the restart they need
- HDMI sound keeps its saved level when the driver starts
- LCD plate: the other keys go on working while Select connects a speaker, and the display says so when something didn't work
- LCD plate: Left, Right and Select work again after a recording has ended; when what played last is gone, a station plays
- Play while stopped also starts the last recording again

## 2026.12.23.15

- HDMI screen: connect a monitor or TV and switch on a picture (what is playing, with logo or cover, clock and level meter), sound through its speakers, or both. Settings, Hardware. Off by default

## 2026.12.23.14

- Files panel: "Safely remove" sits beside the USB drive, and the drive's name moved into the title, which saves two lines

## 2026.12.23.13

- A USB Bluetooth dongle can be used instead of the onboard chip: Settings, Bluetooth, Adapter. The onboard chip stays the default, and takes over by itself when the dongle is pulled out
- A dongle that wasn't chosen stays off. Before, it became the default adapter the moment it was plugged in. If your speaker is already paired with a dongle, the update keeps using it
- "Safely remove" for a USB stick in the Files panel
- Music plays on after you pair a new speaker or switch to another one
- Play works while stopped: it starts what was on last

## 2026.12.23.12

- Bluetooth comes back faster after a crash of the onboard chip: a crash dump starts the recovery at once instead of after a minute, and a chip that hangs no longer holds the restart up for 30 seconds
- Music plays on by itself after such a recovery; when it was quick, the speaker came back but stayed silent
- New installs on a Pi 3 A+ load the onboard WiFi driver with the radio blocked, which made Bluetooth much steadier there. The onboard chip is still used for Bluetooth only

## 2026.12.23.11

- Documentation cleaned up. No change to the program

## 2026.12.23.10

- LCD plate: a station that sends no song title shows its genre, not a piece of its address

## 2026.12.23.9

- README: the LCD plate with buttons and the four-colour Inky pHAT in the overview and status. No change to the program

## 2026.12.23.8

- 16x2 LCD plate with buttons: station and song on the display, volume and next / previous on the keys, an RGB status LED
- Four-colour Inky pHAT (with yellow): supported, but never tried on a real one. Please report on GitHub

## 2026.12.23.7

Fixes from a review of everything new since 22 December:

- Alarms: choosing something to play always ends the alarm, also while it waits for a speaker or rings with the chime; they ring with a full card too; a link playlist is no longer cut off between two links
- The Shut down button no longer waits for a scheduled recording, and the sleep timer's shutdown also happens when the player is busy
- A recording that can't be saved at once is tried again
- Station sync: alarms and recordings on the other box keep their station, and a new station there no longer disappears when another one changed its address
- Undo of a restore survives a full card; an update that could not start can be tried again
- Updates keep the options chosen at install time (from this version on)

## 2026.12.23.6

- Picture picker: stricter check of picture addresses

## 2026.12.23.5

- Safer picture picker: a website can no longer point it at addresses in your home network

## 2026.12.23.4

- Logo search looks at the pictures on a station's website, so every channel of a broadcaster gets its own logo
- Pick from website: choose a logo among the site's pictures in Edit stations
- Very large logos are made smaller when they are stored

## 2026.12.23.3

- Support moved below the tabs in Settings

## 2026.12.23.2

- After an update that was undone or interrupted, what was playing comes back

## 2026.12.23

- Software update from Settings, with the old version put back if the new one does not start
- Backup and restore of all settings in one file
- Scheduled recording of stations, FM and live web links
- Equal loudness between stations
- Sleep timer and alarms
- The same station list on two boxes
