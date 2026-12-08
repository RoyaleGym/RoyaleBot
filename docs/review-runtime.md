# Post-battle JNI abort: missing Play Review runtime

This is an **opt-in workaround**, not an update to rb-build. It targets the
`ReviewManagerFactory` / `GetStaticMethodID` abort reported in
[issue #3](https://github.com/RoyaleGym/RoyaleBot/issues/3).

## Diagnosis and scope

On a prepared Nulls Royale 16.635.1 APK, leaving Training Camp can produce:

```text
ClassNotFoundException: com/google/android/play/core/review/ReviewManagerFactory
JNI DETECTED ERROR IN APPLICATION: java_class == null
in call to GetStaticMethodID
Runtime aborting...
```

The apparent 99% loading hang is a consequence of this app abort in the tested
case. It also reproduces with the PC bot stopped. This is not a repair for every
loading hang or JNI error. The original APK also lacks the class; this does not
establish that rb-build removed it or why the prepared game reaches this path.

The workaround adds the official Review Java runtime and its direct dependencies
as an extra DEX. On the tested device **without Google Play Store**, the request
then returns an unavailable/error result and the game continues to the lobby.
It does not fake a successful review, patch the game engine, or modify the probe.
See Google's [Review integration guide](https://developer.android.com/guide/playcore/in-app-review/kotlin-java)
for the API and its error handling.

**Supported scope of this tool:** the pinned 16.635.1 ARM64 engine, Android 12+
and no Play Store. Runtime validation so far is only MuMu Player 12 / Android 12
(x86_64 with ARM translation), rb-build 0.1.4. This does not change RoyaleBot's
general device support policy, or demonstrate portability to native ARM devices.

This is deliberately **not a complete Play Review SDK integration**: it preserves
the original manifest and resources. In particular, it does not merge
`PlayCoreDialogWrapperActivity`, its theme, Google Play Services metadata, or the
basement library's transitive AndroidX dependencies. A device where Play Store
can provide a successful review flow requires a proper SDK/manifest/resource
integration and separate testing. **Do not use this tool there.** The required
`--no-play-store` flag acknowledges this restriction; it cannot inspect a device.

## Prepare dependencies

Use Python 3.12, Java 17 and Android SDK build-tools with D8, zipalign and
apksigner. The tool uses only the Python standard library. Download these four
official AARs into a directory of your choice; do not unpack or rename them:

| Artifact | Official Google Maven download |
| --- | --- |
| `com.google.android.play:review:2.0.2` | [review-2.0.2.aar](https://dl.google.com/dl/android/maven2/com/google/android/play/review/2.0.2/review-2.0.2.aar) |
| `com.google.android.play:core-common:2.0.4` | [core-common-2.0.4.aar](https://dl.google.com/dl/android/maven2/com/google/android/play/core-common/2.0.4/core-common-2.0.4.aar) |
| `com.google.android.gms:play-services-basement:18.4.0` | [play-services-basement-18.4.0.aar](https://dl.google.com/dl/android/maven2/com/google/android/gms/play-services-basement/18.4.0/play-services-basement-18.4.0.aar) |
| `com.google.android.gms:play-services-tasks:18.2.0` | [play-services-tasks-18.2.0.aar](https://dl.google.com/dl/android/maven2/com/google/android/gms/play-services-tasks/18.2.0/play-services-tasks-18.2.0.aar) |

The SHA-256 values are pinned in `tools/repair_review_runtime.py` and checked
before extraction. No AAR, game file, signing key or generated APK is distributed
in this repository. Obtain dependencies subject to their respective terms.

## Run after rb-build

Keep your input APK and backups. Provide your own signing keystore and a text
file containing its password. Use the existing APK's signing identity if you
have it: a different signer cannot update an installed copy, and uninstalling
can erase its data. This tool never uninstalls, installs, or restores anything.
For a keystore whose key has a separate password, use Android's signing tools
manually; this convenience tool expects the key password to match the store.

From this repository, a PowerShell example (replace all paths and the alias):

```powershell
python tools/repair_review_runtime.py `
  --apk C:/local/nulls-royalebot.apk `
  --out C:/local/nulls-royalebot-reviewfix.apk `
  --aar-dir C:/local/review-aars `
  --java C:/Java/jdk-17/bin/java.exe `
  --build-tools C:/Android/Sdk/build-tools/37.0.0 `
  --keystore C:/private/local.p12 `
  --ks-key-alias local `
  --ks-pass-file C:/private/local.password `
  --report C:/local/reviewfix-report.json `
  --no-play-store
```

The output APK and optional report must not already exist. The tool refuses a
different engine, missing probe, existing factory, duplicate APK entries, or any
SDK class collision across **all** input DEX files. It compiles the four JARs
with D8 (`--min-api 31`), appends a DEX, aligns and signs the APK, then verifies
its signature, alignment and SHA-256 of **every original payload entry**.
Only signing metadata may change; the manifest, original DEX, native libraries
and assets must remain byte-identical. Temporary APKs are removed automatically.

No emulator, root access, bot model, or game download is needed to build it.
Build-tools 37.0.0 and Java 17 were used for the reported validation. Other
toolchains have not been validated.

## Validation and remaining work

The local runtime repair used these same four AAR hashes and D8 options:
415 added classes; original engine, probe, DEX, manifest and assets unchanged.
Rebuilding with this tool produced the identical added DEX (SHA-256
`1e6967674ce79bf4d50a88ba3fc869d3d8aa5b8076ca9a9f62d19201545e736f`),
and verified every original payload entry plus APK signature and alignment.
Two manual Training Camp exits with the bot off and one after successful bot
plays returned to the lobby without restarting the game. This is runtime
evidence for the scoped workaround, not a claim that all devices are fixed.

The automated tests cover multi-DEX class detection, malformed DEX rejection,
dependency tampering, profile checks, and payload preservation. They require no
game files or Google artifacts. Run with `python -m pytest` after installing the
test dependencies used by the repository.

For an integrated rb-build fix, its maintainer can add and retain the required
SDK classes (including classes reached only via JNI) in the packaging step, or
handle failed JNI class lookups safely. The builder/native source is not in this
public tree, so this PR supplies a reproducible post-build workaround instead.
