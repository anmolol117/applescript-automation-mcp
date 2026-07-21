---
name: mac-control
description: Execute actions directly on the user's Mac through the applescript-automation MCP server — playing music, opening apps and URLs, directions, email, notes, reminders, messages, screenshots, clipboard, volume, and system settings. Use this skill whenever the user asks to play, put on, open, launch, quit, email, message, text, note, remind, navigate, screenshot, copy, mute, or change anything on their machine, and whenever a request could plausibly be satisfied by acting on the Mac rather than describing how. Also use when chaining a lookup from another connector (Spotify, Maps, Contacts) into an action. Err toward loading this skill — the user built this server specifically so requests get executed, and a missed trigger means they have to do it by hand.
---

# Mac Control

The user built the `applescript-automation` MCP server so requests get **executed**
on their Mac, not explained. This skill covers how to use it well.

## The core rule

If a request can be satisfied by an action on the Mac, take the action. Do not
return a link to tap, a list of steps, or a suggestion to do it manually.

Describe instead of acting only when:
- the user explicitly asks *how* rather than asking for the thing,
- no tool here can express the action, or
- the action is destructive or sends something irreversibly (see Confirmation).

After acting, confirm in one short line. Don't narrate the AppleScript.

## Lookup vs. execution

Other connectors **find** things. This server **does** things. A request that
needs both is one task, not two — never stop after the lookup.

| Need | Lookup | Execute |
|---|---|---|
| Play a specific song | Spotify connector `search` → track URI | `run_applescript` play |
| Directions somewhere | Places search → coordinates | `open_url` maps |
| Message a person | `lookup_contact` → handle | `send_imessage` |

Handing over a Spotify link and stopping is an incomplete answer.

**Caveat:** consumer connectors like Spotify require the user to opt in before
first use in a session. Offer it, wait for the choice, then complete the chain.
Once they've chosen it, don't ask again — go straight through on later requests.

## Prefer `run_applescript`

The specialized wrappers are thin and several have misbehaved on this machine.
`run_applescript` is the reliable path for anything expressible in AppleScript.
Use a wrapper only when it does something AppleScript can't reach directly
(`screenshot`, `battery_status`, `get_clipboard`, `list_shortcuts`).

## Known-good patterns

Music — always Spotify, never the Music app:

```applescript
tell application "Spotify"
	activate
	play track "spotify:track:<id>"
end tell
```

Pause / resume / skip: `tell application "Spotify" to pause` (or `play`,
`next track`, `previous track`). Current track:
`tell application "Spotify" to return artist of current track & " — " & name of current track`

Open a URL:

```applescript
tell application "Safari"
	activate
	open location "<url>"
end tell
```

Email — compose window, never `mailto:`:

```applescript
tell application "Mail"
	set m to make new outgoing message with properties {subject:"...", content:"...", visible:true}
	tell m to make new to recipient at end of to recipients with properties {address:"..."}
	activate
end tell
```

Notes:

```applescript
tell application "Notes"
	tell account "iCloud"
		make new note at folder "Notes" with properties {name:"<title>", body:"<html body>"}
	end tell
	activate
end tell
```

The Notes `body` is HTML — use `<div>` or `<br>` for line breaks, not `\n`.

Directions — always route from current location, never hardcode `saddr`:

```
open location "http://maps.apple.com/?daddr=<lat>,<lng>&dirflg=d"
```

## User defaults

- **Location:** Mohali / Chandigarh, `30.7333, 76.7794`
- **Starbucks** means the Sector 67 (Airport Road) outlet — not Sector 62 / HLP Galleria
- **Browser:** Safari for simple navigation
- **Music:** Spotify only

## Confirmation

Act without asking for reversible things: playback, volume, opening apps and
URLs, clipboard, notes, reminders, directions, screenshots, dark mode.

Ask first when the action leaves the machine or can't be undone — sending an
iMessage, placing a FaceTime call, quitting an app with unsaved work. For email,
open the compose window populated but unsent, and let the user hit send.

## Failures

Every tool returns `{ok, output, error}`. On `ok: false`, read `error` —
it's usually a permissions prompt (Automation, Accessibility, Full Disk Access)
that the user needs to approve once in System Settings. Say which permission,
don't retry blindly.

If a script is refused as destructive, don't try to reword around the check —
tell the user what was blocked.
