# Keep the LGPL library independently inspectable and replaceable in the portable directory.
module_collection_mode = "py"
hiddenimports = ["pystray._win32"]
excludedimports = ["pystray._appindicator", "pystray._darwin", "pystray._gtk", "pystray._xorg"]
