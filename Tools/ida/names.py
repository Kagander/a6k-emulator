# Names and notes found so far for av-cam 3.21 (see AGENTS.md).  Executed by
# build_db.py and can be re-run on an existing database with run.sh.
import ida_name, ida_bytes, ida_funcs

NAMES = {
    0x43560D38: "os_sem_wait_forever",
    0x43560DA8: "os_flag_set",
    0x43560DE0: "os_flag_wait",
    0x43560EAA: "os_msg_receive",
    0x435612D0: "osal_valloc_msg",          # (queue id, &ptr, size, wait)
    0x43561228: "osal_snd_msg",
    0x435612EC: "osal_free_msg",
    0x4390406C: "osal_alloc_try_then_wait",
    0x4365EDF4: "sdf_ccnr_encode_strip_loop",
    0x4365EB90: "sdf_ccnr_encode_timeout",
    0x438C5D18: "still_post_encode_stage",
    0x436CEA5C: "pre_unit_acquire",
    0x43952658: "zma_open",
    0x43B53084: "zma_job",
    0x43952A34: "zma_isr",
    0x43950E54: "zma_status_dispatch",
    0x4359251A: "eye_sensor_key",
    # sub-micro link (task liro-kliro_99), state object 43E777E4
    0x436BA0E0: "link_task_loop",
    0x436BC140: "link_dispatch",
    0x436BA710: "link_trace_state",
    0x436BA158: "link_post_event",
    0x436BA234: "link_request_with_data",
    0x436BA2C8: "link_request",
    0x436BA47C: "link_latch_strobe",
    0x436BA67C: "link_idle_strobe",
    0x436BA6B8: "link_cmd_idle_tick",
    0x436BB088: "link_start_slot_a",
    0x436BA7D8: "link_fetch_tx_slot_a",
    0x436BAA10: "link_slot_a_done",
    0x436BA9A8: "link_forward_rx_slot_a",
    0x436BB9D8: "link_start_slot_b",
    0x436BB738: "link_build_frame_31",
    0x436BAF54: "link_slot_b_done",
    0x436BAA44: "link_parse_frame_30",
    0x436BB4E4: "link_start_header",
    0x436BA590: "link_header_done",
    0x436BBAC4: "link_start_data_rx",
    0x436BB1C0: "link_data_rx_done",
    0x436BB2D8: "link_start_poll_tx",
    0x436BB2BC: "link_poll_request",
    0x436BA828: "link_poll_tx_done",
    0x436BB250: "link_enqueue_request",
    0x436BA4A8: "link_build_segments",
    0x436BAFB0: "link_sio_cb_command",
    0x436BB030: "link_sio_cb_frame",
    0x436BA44C: "link_row_type",
    0x436BA330: "link_row_allocate",
    0x436BA37C: "link_row_deliver",
    0x436BA3E4: "link_row_poll_done",
    0x436B93B0: "link_drive_s2req",
    0x436BC0A0: "link_task_init",
    0x436BBD3C: "link_module_init",
    0x436BCEF4: "link_load_gpio_config",
    0x43ACAB12: "link_error_log",           # (code, arg, value)
    0x43ACAD62: "link_post_strobe",
    0x43ACAD44: "link_post_tick",
    0x436B8BC4: "caif_alloc_capture_start_res",
    0x436B8CB0: "caif_alloc_focal_length",
    0x436B8E88: "caif_alloc_exposure_end",
    0x436B8D9C: "caif_alloc_pupil_position",
    0x436B8F74: "caif_alloc_capture_data",
    0x436B906C: "caif_alloc_ebc",
    # SIO driver
    0x4399037C: "sio_request_handler",
    0x43990348: "sio_configure_start",
    0x4398FF50: "sio_start_segment",
    0x43990210: "sio_segment_done",
    0x4398FBC4: "sio_irq",
    0x43990AFC: "sio_start_bit_busy",
    0x43990C18: "sio_copy_rx",              # (channel, dst, len)
    0x43B5E2BC: "gpio_read_level",
}
DATA = {
    0x43E777E4: "link_object",
    0x43E777F2: "link_state",
    0x43E777F3: "link_substate",
    0x43E959F7: "log_flag_IMAGING_CAP",
}
for ea, n in NAMES.items():
    f = ida_funcs.get_func(ea)
    if f and f.start_ea != ea:
        ida_bytes.set_cmt(ea, n, 0)       # inside a function: comment only
    else:
        ida_name.set_name(ea, n, ida_name.SN_NOWARN | ida_name.SN_FORCE)
for ea, n in DATA.items():
    ida_name.set_name(ea, n, ida_name.SN_NOWARN | ida_name.SN_FORCE)
print("[names] applied", len(NAMES) + len(DATA))
