#!/usr/bin/env python3
"""
Keithley 2000 Voltage Logger with On-Demand Resistance Annotations

- Continuously logs DC voltage readings from a Keithley 2000 (or similar) over RS-232.
- While logging, you can type a resistance value (in ohms) into the terminal and press Enter.
  The program will immediately take an additional voltage reading and write a CSV row that includes
  your resistance at that exact timestamp.
- Regular voltage samples are also logged at a fixed interval (with an empty resistance column).

CSV columns:
timestamp_iso, elapsed_s, voltage_v, resistance_ohm

Quit with Ctrl+C.
"""

import csv
import queue
import sys
import threading
import time
from datetime import datetime

try:
    import serial
except ImportError:
    print("ERROR: pyserial is not installed. Install with 'pip install pyserial' and try again.")
    sys.exit(1)

# -----------------------------
# Hardcoded user configuration
# -----------------------------
PORT = "COM4"                      # Serial port
BAUD = 9600                        # Baud rate
INTERVAL = 0.5                     # Sampling interval (seconds)
OUT_FILE = "k2000_voltage_log.csv" # Output CSV filename
DURATION = None                    # Optional duration in seconds (None = run until Ctrl+C)
CMD_TIMEOUT = 1.0                  # Serial command timeout
SEND_INIT = True                   # Whether to send init SCPI commands (CONF:VOLT:DC)
# -----------------------------


def ohms_from_text(txt: str):
    """Parse a resistance string like '12345', '10k', '2.2M' into ohms (float)."""
    s = txt.strip()
    if not s:
        raise ValueError("Empty resistance input.")

    mult = 1.0
    if s[-1] in ("k", "K"):
        mult = 1e3
        s = s[:-1]
    elif s[-1] in ("m", "M"):
        mult = 1e6
        s = s[:-1]

    val = float(s)
    return val * mult


def input_worker(res_q: queue.Queue, stop_event: threading.Event):
    """Read resistance values from stdin and push them into a queue."""
    prompt = ("\nType a resistance in ohms and press Enter to annotate "
              "(e.g., 11342.7, 10k, 2.2M). Press Ctrl+C to quit.\n")
    sys.stdout.write(prompt)
    sys.stdout.flush()

    while not stop_event.is_set():
        try:
            line = sys.stdin.readline()
            if not line:  # EOF
                time.sleep(0.1)
                continue
            try:
                r_ohm = ohms_from_text(line)
                res_q.put(r_ohm)
                sys.stdout.write(f"[INPUT] Will log resistance annotation: {r_ohm:.6g} Ω\n")
                sys.stdout.flush()
            except Exception as e:
                sys.stdout.write(f"[WARN] Could not parse resistance '{line.strip()}': {e}\n")
                sys.stdout.flush()
        except Exception as e:
            sys.stdout.write(f"[WARN] Input thread error: {e}\n")
            sys.stdout.flush()
            time.sleep(0.2)


def open_serial(port: str, baud: int, timeout: float):
    try:
        ser = serial.Serial(port, baudrate=baud, timeout=timeout,
                            bytesize=serial.EIGHTBITS,
                            parity=serial.PARITY_NONE,
                            stopbits=serial.STOPBITS_ONE)
        time.sleep(1.0)  # allow port to settle
        return ser
    except serial.SerialException as e:
        print(f"ERROR: Could not open {port}: {e}")
        sys.exit(1)


def write_cmd(ser: serial.Serial, cmd: str):
    if not cmd.endswith("\n"):
        cmd += "\n"
    ser.write(cmd.encode("ascii", errors="ignore"))


def query_voltage(ser: serial.Serial) -> float:
    """Query DC voltage once. Returns float volts."""
    write_cmd(ser, "MEAS:VOLT:DC?")
    raw = ser.readline().decode("ascii", errors="ignore").strip()
    if not raw:
        write_cmd(ser, "MEAS:VOLT:DC?")
        raw = ser.readline().decode("ascii", errors="ignore").strip()
    return float(raw)


def init_meter(ser: serial.Serial):
    try:
        write_cmd(ser, "CONF:VOLT:DC")
        time.sleep(0.05)
        write_cmd(ser, "INIT:CONT OFF")
        time.sleep(0.05)
    except Exception:
        pass


def now_iso() -> str:
    return datetime.now().isoformat(timespec="milliseconds")


def main():
    ser = open_serial(PORT, BAUD, CMD_TIMEOUT)

    if SEND_INIT:
        init_meter(ser)

    # Prepare CSV
    f = open(OUT_FILE, "w", newline="")
    writer = csv.writer(f)
    writer.writerow(["timestamp_iso", "elapsed_s", "voltage_v", "resistance_ohm"])
    f.flush()

    # Start input thread
    res_q: queue.Queue[float] = queue.Queue()
    stop_event = threading.Event()
    t_in = threading.Thread(target=input_worker, args=(res_q, stop_event), daemon=True)
    t_in.start()

    print(f"[INFO] Logging to {OUT_FILE}")
    print(f"[INFO] Port={PORT}, Baud={BAUD}, Interval={INTERVAL}s, Duration={DURATION or '∞'}")

    t0 = time.time()
    next_sample = t0

    try:
        while True:
            now = time.time()
            if DURATION is not None and (now - t0) >= DURATION:
                print("[INFO] Reached duration limit. Stopping.")
                break

            # Periodic voltage logging
            if now >= next_sample:
                try:
                    v = query_voltage(ser)
                    ts = now_iso()
                    elapsed = now - t0
                    writer.writerow([ts, f"{elapsed:.3f}", f"{v:.9g}", ""])
                    f.flush()
                    print(f"[V] {ts} | t={elapsed:8.3f}s | V={v:.9g} V")
                except Exception as e:
                    print(f"[WARN] Voltage query failed: {e}")
                next_sample += INTERVAL

            # Resistance annotations
            try:
                r_ohm = res_q.get_nowait()
            except queue.Empty:
                r_ohm = None

            if r_ohm is not None:
                try:
                    v_now = query_voltage(ser)
                except Exception as e:
                    print(f"[WARN] Voltage query (for resistance annotation) failed: {e}")
                    v_now = float("nan")

                ts = now_iso()
                elapsed = time.time() - t0
                writer.writerow([ts, f"{elapsed:.3f}", f"{v_now:.9g}", f"{r_ohm:.9g}"])
                f.flush()
                print(f"[R] {ts} | t={elapsed:8.3f}s | V={v_now:.9g} V | R={r_ohm:.6g} Ω (annotated)")

            time.sleep(0.01)

    except KeyboardInterrupt:
        print("\n[INFO] Stopping (Ctrl+C).")
    finally:
        stop_event.set()
        try: ser.close()
        except Exception: pass
        try: f.close()
        except Exception: pass
        print("[INFO] Closed serial and file. Goodbye!")


if __name__ == "__main__":
    main()
