"""Engineering priorities and provisional normalisation scales. Manufacturer limits are checked separately."""
IMPORTANCE = {
    'soak_duration': 10,
    'soak_temperature': 9,
    'peak_temperature': 9,
    'near_peak': 9,
    'tal': 8,
    'pcb_thickness': 8,
    'preheat_temperature': 7,
    'ramp_cooling': 6,
    'time_to_peak': 6,
    'pcb_layers': 5,
}
SCALES = {
    'soak_duration': 30.0,         # s
    'soak_temperature': 15.0,      # degrees C, RMS of endpoints
    'peak_temperature': 10.0,      # degrees C (maximum ceiling only)
    'near_peak': 10.0,             # s, maximum ceiling
    'tal': 30.0,                   # s
    'pcb_thickness': 0.4,         # mm; contextual only until calibrated
    'preheat_temperature': 15.0,   # degrees C
    'ramp_cooling': 1.0,          # degrees C/s, hard constraint
    'time_to_peak': 30.0,         # s; no MPN data in current schema
    'pcb_layers': 2.0,            # layers; contextual only
}
