---
name: android-apk
description: "Unpack an APK, read the manifest and smali, hook the parts that only work on a device. Use when working on: mobile, android, apk."
license: MIT
metadata:
  category: mobile
  tags: mobile, android, apk
  tools: jadx
  optional-tools: apktool, adb, frida
---

# Android APK analysis

An APK is a zip with opinions. Rust, Kotlin, Flutter and React Native all ship
inside the same container and none of them look like Java.

## Order of steps

1. **Manifest first.** `aapt2 dump badging` or the `AndroidManifest.xml` in
   jadx: package, version, permissions, exported components. The permissions
   list is a summary of what the app is allowed to be.
2. **Native code check.** Any `lib/*/lib*.so` in the zip means the interesting
   logic is probably not in the dex. Note the ABIs before going further.
3. **Dex level.** `jadx -d out app.apk`, then read from `MainActivity` inward,
   and from the network layer outward. Signing, crypto and auth are usually
   named honestly in third-party SDKs and dishonestly in first-party code.
4. **Resources and config.** `apktool d` when you need the real XML, the
   `assets/` folder, or `google-services.json`. Flutter apps keep Dart in
   `libapp.so`; React Native keeps JS in `index.android.bundle`, which is
   readable after decompressing.
5. **Only then the device.** `adb shell` to install and run a build you are
   authorised to test; `frida` to hook the function you identified statically.
6. **Record the trust boundary.** What is checked on the client and never on
   the server is the finding, not a curiosity.

## What people get wrong

- Reading only the dex. Most modern apps do the real work in a `.so`.
- Confusing obfuscation with encryption. `a.b.c()` is obfuscation; a decrypted
  string that turns back into readable text is not a secret, it is a delay.
- Running Frida on a phone that is not yours. Hooking a live app on a shared
  device is somebody else's problem waiting to happen; use a test device.

## Definition of done

You can say where the app's decisions are made (client or server), what it
sends and to whom, and which piece of code enforces each rule — with a file and
line to point at.

## With the tools here

`jadx` for the dex, `apktool` for resources, `adb` for a device or emulator,
`frida` for hooks. For native libraries, `function-recovery` is the next skill,
not this one.
