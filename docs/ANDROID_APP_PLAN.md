# Standalone Android App Plan: WhatsApp Collator & Backup

## 1. Scope & Architecture
- **Zero HTML / HTTP Server / WebView**: 100% native Android (**Kotlin + Jetpack Compose**).
- **WhatsApp Engine (`whatsmeow` via `gomobile`)**: Compile `whatsmeow` + a Go bridge into `wa_bridge.aar` (`arm64-v8a` & `armeabi-v7a`).
- **In-Process Communication**: Native Compose UI observes `WhatsAppMonitorService` directly via Kotlin `StateFlow`/`SharedFlow` and **Room DB** solely to view the live message stream and configure the background worker.
- **Excluded from Android Version**: No AI (`agy`/Gemini) and no call handling/popups.

## 2. 24/7 Background Persistence
- **Foreground Service (`WhatsAppMonitorService`)** with persistent notification (`dataSync|remoteMessaging`).
- **Battery Optimization Exemption** prompt (`ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS`).
- **Auto-Start on Reboot (`BootReceiver`)** + **15-min `WorkManager` watchdog**.

## 3. Features
- **Connection**: Both **Link with Phone Number** (8-digit pairing code) and **QR Code**.
- **Direct Chat**: Searchable list of groups, contacts, self-chat, and manual phone/JID entry.
- **Group Lists & Collator**: One-at-a-time wizard, **Edit List** scrollable checkbox dialog (`Save`/`Cancel`), trigger actions (`forward`, `digest`, `react_emoji`, `log_file`), and **Live Collated List Stream** (arrival order, scrollbar, no auto-scroll by default, optional toggle).
- **Full Media Forwarding + Local Cache**: Downloads and forwards images, audio/voice notes, video, and documents with a configurable cache size limit.
- **Backup Group URLs**: Export admin group `https://chat.whatsapp.com/...` URLs (one per line) to `.txt` via Android Storage Access Framework.
- **Top-Right `README` Button**: In-app documentation sheet.

## 4. Build Prerequisites (On Build Machine)
1. **Go 1.22+** & `gomobile` (`go install golang.org/x/mobile/cmd/gomobile@latest && gomobile init`)
2. **JDK 17**
3. **Android SDK + NDK** (via Android Studio or `sdkmanager`)
4. **Gradle** (wrapper included in Android project)
