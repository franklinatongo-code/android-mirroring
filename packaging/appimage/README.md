# AppImage packaging

The AppImage is built from the existing sendable folder, so the runtime
contents stay identical to the zip/tar releases.

```bash
# One-time: get appimagetool
curl -fL -o /tmp/appimagetool \
  https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-x86_64.AppImage
chmod +x /tmp/appimagetool

# Build
APPIMAGETOOL=/tmp/appimagetool scripts/build-appimage.sh
```

Defaults:

- input: `../full sendable offline launch`
- output: `../Android-Mirror-x86_64.AppImage`

You can also pass the input bundle and output path explicitly:

```bash
APPIMAGETOOL=/tmp/appimagetool scripts/build-appimage.sh \
  "/path/to/full sendable offline launch" \
  "/path/to/Android-Mirror-x86_64.AppImage"
```

## First run

`AppRun` copies the bundle to `~/.local/share/android-mirror/<VERSION>`,
points a stable `current` symlink at it, creates the desktop/menu entry,
then launches from the installed copy. This keeps adb, scrcpy and the
notification bridge off the read-only AppImage mount, so the image can
unmount and the user can delete the AppImage afterward.

If the phone is not ready, a Tk dialog shows the USB-debugging steps and a
**Try again** button instead of failing silently.

## Version

Update `VERSION` before building a new release. The desktop entry and
`X-AppImage-Version` should match the release tag (`1.4.0` for
`v1.4.0-offline`).
