# Upstream mods vs the a6000 (survey, 2026-11-30)

Every mod in ivica00/bionz-x-research `mods/` was checked against the ILCE-6000 3.21 firmware.
One agent read each mod's source and evidence and searched the a6000 Linux userland and
av-cam.bin for the equivalent code. A second agent then tried to refute every "feasible" claim
by redoing the byte searches and disassembly. The table gives the result after that second
check. "Camera" = tested on a real camera upstream.

| Upstream mod | Camera | a6000 result |
| :--- | :---: | :--- |
| perf_fix | | **Ported** (PerfFix row). Works, but the a6000 UI barely animates, so no visible effect. |
| arri_isp / Arrivederci | yes | **Ported** as Look > LogC3 (a6000 ISP gamma + matrix, addresses verified on a real a6000 by upstream's a6000 look kit). |
| film_sims / classic_chrome | | **Ported** as Look > Classic Chrome (same S-curve and matrix math, applied to the a6000 ISP). |
| a6000/look presets | yes (gamma, matrix) | **Ported** as Look > S-Log2 and Look > Black & White. |
| film_sims (other 11 recipes) | | Not ported: they compile to the 3D LUT, and the a6000 3D-LUT path has never been tested. |
| menu_touch_full | yes | Impossible: the a6000 has no touch panel. |
| silent_shutter_unlock | yes | Impossible: the a6000 has no Silent Shooting. |
| silent_flash_unlock | yes | Impossible: depends on Silent Shooting. |
| photon_bin_6mp (Option 1, RAW 2x2 binning) | yes (a6100) | **Medium, large effort.** The a6000 counterparts exist (libmpr `dcf_Exif::MakeRawMainIfds`, libObj `MakeRawInfoArea`, `ConPutWriteStill` at libmpr+0x716AB0), and the emulator writes ARWs, so it is testable. It needs the a6000 cRAW layout and a new hook. Option 3 (IMX284 sensor registers) does not apply. |
| wifisync | yes | Medium for the capture hook (ConPutWriteStill, reproduced byte for byte). The 5 GHz access-point bring-up is unverified and cannot be tested in the emulator. |
| bitrate_boost | | Low. The a6000 encoder is a different stack (Mojito; XAVC S rows at av-cam VA 0x43BCD290 / 0x43BCC824, stock 50M). The table is found, but whether XAVC S runs CBR (which ignores the table) is unknown. The emulator does not encode. |
| movie_nr | | Low. The NR code is found, but the a6000 has no CAMNRMOV/CAMNRSTL blocks. |
| dcv_soft | | Low. The a6000 ships the dcv/psf tables, but no code was found that loads the movie table from disk. |
| focus_bracket (a6100, a7c) | | Low. The focus-step message path is found (libObj ActionExeFocusDrive), but there is no verified shutter trigger, and step direction/units need a real lens. |
| rear_lcd_60fps | | None: no equivalent backup setting on the a6000. |
| slog3_ext, usb_streaming_test | | None: no S-Log3 / no UVC path on the a6000. |
| open_gate family, rcraw_* | | Low: sensor/readout work for other sensors; nothing testable in the emulator. |
| codec10, mods_tab_look | yes | Low: CPU video codec research / a6400 tab artwork. Not useful as a6000 rows. |

Full per-mod findings with addresses: the workflow journal of this session (not in the repo).
