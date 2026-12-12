"""Optional experiment feature streams shared by ingestion and CSV export."""
import math

EVENT_NAMES = ('boarded', 'door_closed', 'exited')
FEATURE_FIELDS = {
    'echo': ['peak_db'] + ['echo_' + str(n) for n in (1, 2, 3, 4, 6, 8, 12, 16, 24, 32, 48, 64)] + ['noise'],
    'sound': ['db_' + str(n) for n in (60, 125, 250, 500, 1000, 2000, 4000, 8000)],
    'wifi': ['ap', 'rssi', 'frequency'],
}


def inference_rows(rows):
    """Validate feature rows and keep them out of motion inference."""
    sensors = []
    has_features = False
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError('Invalid sensor row')
        name = row.get('name')
        if name not in FEATURE_FIELDS:
            sensors.append(row)
            continue
        has_features = True
        time = row.get('time')
        values = row.get('values')
        if (type(time) is not int or not 0 < time < 2**63 or not isinstance(values, dict)
                or set(values) != set(FEATURE_FIELDS[name])):
            raise ValueError('Invalid experiment feature fields')
        if name == 'wifi':
            ap, rssi, freq = (values[k] for k in FEATURE_FIELDS[name])
            if (type(ap) is not int or ap < 0
                    or (ap == 0 and (rssi is not None or freq is not None))
                    or (ap > 0 and (type(rssi) is not int or type(freq) is not int or freq <= 0))):
                raise ValueError('Invalid Wi-Fi feature row')
        elif any(type(value) not in (int, float) or not math.isfinite(value) for value in values.values()):
            raise ValueError('Invalid acoustic feature row')
    if has_features and not any(row.get('name') in ('motion', 'barometer') for row in sensors):
        return []
    return sensors

EVENT_NAMES += ('stair_entry', 'landing', 'stair_exit', 'hesitation')
