# AVD device art frames

These phone frames come from the Android Open Source Project device-art
resources used by Android Studio's Device Manager / AVD emulator skin:

- https://github.com/JetBrains/android/tree/master/artwork/resources/device-art-resources
- https://android.googlesource.com/platform/tools/adt/idea/+/refs/heads/mirror-goog-studio-main/artwork/resources/device-art-resources/

`pixel_9` is used by default. Modern device art is 20:9 while the Galaxy S8+
screen is 18.5:9, so the viewer compresses only the straight middle band of the
artwork to make the cut-out match the phone exactly. `pixel_8` is available as
an alternative modern frame, and `pixel_3a` (1080x2220, 18.5:9) is kept for
comparison.

The artwork is licensed under the Apache License, Version 2.0:

    Copyright (C) 2025 The Android Open Source Project

    Licensed under the Apache License, Version 2.0 (the "License");
    you may not use this file except in compliance with the License.
    You may obtain a copy of the License at

        http://www.apache.org/licenses/LICENSE-2.0

    Unless required by applicable law or agreed to in writing, software
    distributed under the License is distributed on an "AS IS" BASIS,
    WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
    See the License for the specific language governing permissions and
    limitations under the License.

Each frame folder contains:

- `layout` — screen size, display offset, overall frame size, and art filenames
- `back.webp` / `port_back.webp` — bezel/body behind the screen
- `mask.webp` / `rounded_corners.webp` — corner, camera, and glare mask drawn over the screen (optional)
- `port_fore.webp` — additional foreground overlay drawn on top (optional)
