package com.antigravity.whatsappcollator.ui

const val APP_README_TEXT = """
# WhatsApp Collator TT (Android)

A 100% native Android app (no HTML server or WebView) that runs continually in the background using a Foreground Service and whatsmeow.

## 1. Linking WhatsApp
- Tap **Connect** on the **Connection** tab.
- **Same-phone setup (recommended):** Enter your phone number (with country code, e.g. `15551234567`) and tap **Get 8-Digit Pairing Code**. Enter that code in WhatsApp -> Linked Devices -> Link with phone number.
- **Second-phone setup:** Scan the QR code shown on screen.

## 2. Background Reliability (24/7)
- Keep the persistent notification enabled so Android does not kill the background worker.
- Tap **Disable Battery Optimization** on the **Backup & Settings** tab so Doze mode does not pause message forwarding.
- Enable **Auto-Start on Reboot** if you want the collator to resume automatically after restarting your phone.

## 3. Group Lists & Auto-Collator
- Tap **Load Joined Groups** to review groups one at a time in the wizard, creating new lists or adding to existing lists.
- Tap **Edit** next to any list name (or **Edit List** next to the live stream dropdown) to check/uncheck groups in a scrollable list and tap **Save** or **Cancel**.
- Attach rules (`forward`, `digest`, `react_emoji`, `log_file`) and pick receivers from existing chats or manual phone/JID entry.
- **Live Collated List Stream**: Shows incoming messages from all groups in the selected list in exact arrival order (including images, audio, video, and docs). Auto-scroll is OFF by default.

## 4. Direct Chat & Group URL Backup
- **Direct Chat**: Filter any joined group, contact, or self-chat (or enter a phone/JID) to send messages directly.
- **Backup Group URLs**: Exports `https://chat.whatsapp.com/...` invite links (one per line) for all groups where you are an admin, then saves them as `group_links.txt`.
"""
