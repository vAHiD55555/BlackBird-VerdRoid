[app]

# (str) Title of the application
title = BlackBird Mobile

# (str) Package name
package.name = blackbirdmobile

# (str) Package domain (needed for android/ios packaging)
package.domain = org.blackbird

# (str) Source code where the main.py lives
source.dir = .

# (list) Source files to include (let empty to include all the files)
source.include_exts = py,png,jpg,kv,atlas,svg,ttf

# (list) Requirements
requirements = python3,kivy

# (str) Supported orientation (portrait, landscape, sensor)
orientation = portrait

# (str) Android arch
archs = armeabi-v7a

# (str) Version of the application
version = 3.4.0

# (str) Android version
android.minapi = 21
android.targetapi = 34

# (list) Permissions
android.permissions = INTERNET

# (str) Android entry point
android.entrypoint = org.kivy.android.PythonActivity

# (str) Android service title
android.sticky_service_title = BlackBird

# (str) Android service icon
android.icon = android/assets/icon.png

# (str) Android splash image
android.splash = android/assets/splash.png

[buildozer]

# (int) Log level (0 = error only, 1 = info, 2 = debug)
log_level = 2
