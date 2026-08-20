"""
Smart Parking System - PC server

- ESP32-CAM streams continuously to /upload -> shown live on the home page
- When the ultrasonic sensor detects a car, the ESP32 also POSTs a frame to
  /check_plate, which locates + reads the plate, checks it against
  PostgreSQL, logs the event, and responds with an authorization decision
  the ESP32 uses to open the servo/gate and light the correct LED.
- /register, /vehicles, /history provide a basic web UI for managing
  authorized vehicles and reviewing past events.

Install dependencies:
    pip install flask opencv-python easyocr psycopg2-binary numpy yolov5 python-dotenv

Run:
    python parking_server.py
"""

import os
import re
import time
import threading

import cv2
import numpy as np
import psycopg2
from flask import Flask, request, jsonify, Response, render_template, redirect, url_for
from dotenv import load_dotenv

load_dotenv()

app = Flask(__name__)


def get_connection():
    return psycopg2.connect(**DB_CONFIG)

# ---------------------------------------------------------------------------
# PostgreSQL connection - reads from a .env file in the same folder:
#   DB_HOST=localhost
#   DB_PORT=5432
#   DB_NAME=parking_db
#   DB_USER=postgres
#   DB_PASSWORD=yourpassword
# ---------------------------------------------------------------------------
DB_CONFIG = {
    "host": os.getenv("DB_HOST"),
    "port": int(os.getenv("DB_PORT", 5432)),
    "dbname": os.getenv("DB_NAME"),
    "user": os.getenv("DB_USER"),
    "password": os.getenv("DB_PASSWORD"),
}

# ---------------------------------------------------------------------------
# Live feed state (shared, protected by a lock)
# ---------------------------------------------------------------------------
feed_lock = threading.Lock()
latest_frame_bytes = None


# ---------------------------------------------------------------------------
# Pretrained license plate detector (YOLOv5, fine-tuned specifically for
# plate detection) + EasyOCR for reading the text - both loaded once at
# startup. First run downloads the weights automatically.
# ---------------------------------------------------------------------------
print("Loading license plate detector...")
import yolov5
import torch

# PyTorch 2.6+ defaults torch.load to weights_only=True for security, which
# the (older, unmaintained) yolov5 package doesn't account for. We trust this
# specific model from a known source, so load it with the older behavior.
_original_load = torch.load
torch.load = lambda *args, **kwargs: _original_load(*args, **{**kwargs, "weights_only": False})

plate_model = yolov5.load("keremberke/yolov5s-license-plate")
plate_model.conf = 0.4     # confidence threshold - raise if you get false positives
plate_model.iou = 0.45
plate_model.max_det = 1    # we only care about the single best plate per frame

torch.load = _original_load  # restore normal behavior for everything after this
print("Plate detector ready.")

print("Loading EasyOCR model...")
import easyocr
reader = easyocr.Reader(["en"])
print("EasyOCR ready.")


def locate_plate(image):
    """Runs the pretrained YOLOv5 plate detector on the frame.
    Returns the cropped plate region, or None if nothing detected."""
    results = plate_model(image, size=640)
    predictions = results.pred[0]  # tensor: [x1, y1, x2, y2, conf, class]

    if predictions.shape[0] == 0:
        return None

    best = predictions[predictions[:, 4].argmax()]
    x1, y1, x2, y2 = [int(v) for v in best[:4]]

    x1, y1 = max(0, x1), max(0, y1)
    x2, y2 = min(image.shape[1], x2), min(image.shape[0], y2)

    if x2 <= x1 or y2 <= y1:
        return None

    return image[y1:y2, x1:x2]


def read_plate_text(image):
    """Locate the plate, isolate the center, and filter out side characters."""
    crop = locate_plate(image)
    
    if crop is not None:
        # If YOLO finds the plate, physically slice off the left 15% (Amharic chars) 
        # and the right 15% (stacked letters) so EasyOCR never even sees them.
        h, w, _ = crop.shape
        target = crop[:, int(w * 0.15):int(w * 0.85)]
    else:
        # If YOLO fails, use the whole image but it will be prone to background noise
        target = image

    # width_ths=0.1 forces EasyOCR to keep separated text in separate boxes
    # rather than gluing the whole plate into one giant string.
    results = reader.readtext(target, width_ths=0.1)
    
    if not results:
        return None

    best_text = ""
    
    for (bbox, text, prob) in results:
        # Strip out spaces and punctuation
        clean_text = re.sub(r"[^A-Za-z0-9]", "", text).upper()
        
        # Filter out short noise. Circled numbers and stacked letters 
        # usually register as 1 or 2 characters. Main plates are 4+ characters.
        if len(clean_text) >= 4:
            # If we find multiple text blocks, keep the longest one
            if len(clean_text) > len(best_text):
                best_text = clean_text

    return best_text[:10] if best_text else None


def check_authorized(plate_text):
    """Looks up the plate in authorized_vehicles. Only counts as authorized
    if the row exists AND is_active is TRUE.
    Returns (authorized: bool, driver_name: str or None)."""
    if not plate_text:
        return False, None

    conn = get_connection()
    cur = conn.cursor()
    cur.execute(
        "SELECT driver_name FROM authorized_vehicles "
        "WHERE UPPER(plate_number) = %s AND is_active = TRUE LIMIT 1",
        (plate_text,)
    )
    row = cur.fetchone()
    cur.close()
    conn.close()

    if row:
        return True, row[0]
    return False, None


def log_authorized_entry(plate_text, driver_name, photo_bytes):
    conn = get_connection()
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO parking_record (plate_number, driver_name, license_at_entry_photo) "
        "VALUES (%s, %s, %s)",
        (plate_text, driver_name, psycopg2.Binary(photo_bytes))
    )
    conn.commit()
    cur.close()
    conn.close()


def log_unauthorized_attempt(plate_text, photo_bytes):
    conn = get_connection()
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO unauthorized_visited_vehicles (plate_number, license_at_entry_photo) "
        "VALUES (%s, %s)",
        (plate_text, psycopg2.Binary(photo_bytes))
    )
    conn.commit()
    cur.close()
    conn.close()


# ---------------------------------------------------------------------------
# Home page + live feed
# ---------------------------------------------------------------------------
@app.route("/")
def home():
    return render_template("index.html")


@app.route("/upload", methods=["POST"])
def upload_frame():
    """Continuous stream frames from the ESP32, used for the live feed."""
    global latest_frame_bytes

    if not request.data:
        return "No image data", 400

    with feed_lock:
        latest_frame_bytes = request.data

    return "OK", 200


def generate_stream():
    while True:
        with feed_lock:
            frame_bytes = latest_frame_bytes

        if frame_bytes is None:
            time.sleep(0.05)
            continue

        yield (
            b"--frame\r\n"
            b"Content-Type: image/jpeg\r\n\r\n" + frame_bytes + b"\r\n"
        )
        time.sleep(0.03)


@app.route("/video_feed")
def video_feed():
    return Response(generate_stream(), mimetype="multipart/x-mixed-replace; boundary=frame")


# ---------------------------------------------------------------------------
# Vehicle registration
# ---------------------------------------------------------------------------
@app.route("/register", methods=["GET"])
def register_form():
    return render_template("register.html")


@app.route("/register", methods=["POST"])
def register_submit():
    plate_number = request.form.get("plate_number", "").strip().upper()[:10]
    driver_name = request.form.get("driver_name", "").strip()
    phone_number = request.form.get("phone_number", "").strip()

    if not plate_number or not driver_name:
        return "Plate number and driver name are required", 400

    driver_photo_file = request.files.get("driver_photo")
    car_photo_file = request.files.get("car_photo")

    driver_photo_bytes = driver_photo_file.read() if driver_photo_file and driver_photo_file.filename else None
    car_photo_bytes = car_photo_file.read() if car_photo_file and car_photo_file.filename else None

    conn = get_connection()
    cur = conn.cursor()
    # ON CONFLICT: re-registering an existing plate updates its info and
    # re-activates it (handy if a vehicle was previously deactivated)
    cur.execute(
        """
        INSERT INTO authorized_vehicles
            (plate_number, driver_name, driver_photo, car_photo, phone_number, is_active)
        VALUES (%s, %s, %s, %s, %s, TRUE)
        ON CONFLICT (plate_number) DO UPDATE SET
            driver_name = EXCLUDED.driver_name,
            driver_photo = COALESCE(EXCLUDED.driver_photo, authorized_vehicles.driver_photo),
            car_photo = COALESCE(EXCLUDED.car_photo, authorized_vehicles.car_photo),
            phone_number = EXCLUDED.phone_number,
            is_active = TRUE
        """,
        (
            plate_number,
            driver_name,
            psycopg2.Binary(driver_photo_bytes) if driver_photo_bytes else None,
            psycopg2.Binary(car_photo_bytes) if car_photo_bytes else None,
            phone_number,
        )
    )
    conn.commit()
    cur.close()
    conn.close()

    return render_template("register_success.html", plate_number=plate_number, driver_name=driver_name)


# ---------------------------------------------------------------------------
# Vehicle list / management
# ---------------------------------------------------------------------------
@app.route("/vehicles")
def list_vehicles():
    conn = get_connection()
    cur = conn.cursor()
    cur.execute(
        "SELECT plate_number, driver_name, phone_number, is_active, "
        "(driver_photo IS NOT NULL) AS has_driver_photo, "
        "(car_photo IS NOT NULL) AS has_car_photo "
        "FROM authorized_vehicles ORDER BY authorized_at DESC"
    )
    columns = ["plate_number", "driver_name", "phone_number", "is_active", "has_driver_photo", "has_car_photo"]
    vehicles = [dict(zip(columns, row)) for row in cur.fetchall()]
    cur.close()
    conn.close()

    return render_template("vehicles.html", vehicles=vehicles)


@app.route("/photo/<plate_number>/<which>")
def serve_photo(plate_number, which):
    column = "driver_photo" if which == "driver" else "car_photo" if which == "car" else None
    if column is None:
        return "Invalid photo type", 400

    conn = get_connection()
    cur = conn.cursor()
    cur.execute(f"SELECT {column} FROM authorized_vehicles WHERE plate_number = %s", (plate_number,))
    row = cur.fetchone()
    cur.close()
    conn.close()

    if not row or row[0] is None:
        return "No photo found", 404

    return Response(bytes(row[0]), mimetype="image/jpeg")


@app.route("/vehicles/<plate_number>/toggle", methods=["POST"])
def toggle_vehicle(plate_number):
    conn = get_connection()
    cur = conn.cursor()
    cur.execute(
        "UPDATE authorized_vehicles SET is_active = NOT is_active WHERE plate_number = %s",
        (plate_number,)
    )
    conn.commit()
    cur.close()
    conn.close()
    return redirect(url_for("list_vehicles"))


# ---------------------------------------------------------------------------
# Parking history (combines authorized entries + unauthorized attempts)
# ---------------------------------------------------------------------------
@app.route("/history")
def history():
    conn = get_connection()
    cur = conn.cursor()

    cur.execute(
        "SELECT record_id, plate_number, driver_name, entry_time, "
        "(license_at_entry_photo IS NOT NULL) AS has_photo "
        "FROM parking_record ORDER BY entry_time DESC LIMIT 100"
    )
    authorized_rows = cur.fetchall()

    cur.execute(
        "SELECT visiting_id, plate_number, tried_entry_time, "
        "(license_at_entry_photo IS NOT NULL) AS has_photo "
        "FROM unauthorized_visited_vehicles ORDER BY tried_entry_time DESC LIMIT 100"
    )
    unauthorized_rows = cur.fetchall()

    cur.close()
    conn.close()

    events = []
    for record_id, plate_number, driver_name, entry_time, has_photo in authorized_rows:
        events.append({
            "event_id": record_id,
            "source": "authorized",
            "plate_number": plate_number,
            "driver_name": driver_name,
            "event_time": entry_time,
            "authorized": True,
            "has_photo": has_photo,
        })

    for visiting_id, plate_number, tried_entry_time, has_photo in unauthorized_rows:
        events.append({
            "event_id": visiting_id,
            "source": "unauthorized",
            "plate_number": plate_number,
            "driver_name": None,
            "event_time": tried_entry_time,
            "authorized": False,
            "has_photo": has_photo,
        })

    events.sort(key=lambda e: e["event_time"], reverse=True)
    events = events[:100]

    return render_template("history.html", events=events)


@app.route("/history_photo/<source>/<int:event_id>")
def history_photo(source, event_id):
    if source == "authorized":
        table, id_col, photo_col = "parking_record", "record_id", "license_at_entry_photo"
    elif source == "unauthorized":
        table, id_col, photo_col = "unauthorized_visited_vehicles", "visiting_id", "license_at_entry_photo"
    else:
        return "Invalid source", 400

    conn = get_connection()
    cur = conn.cursor()
    cur.execute(f"SELECT {photo_col} FROM {table} WHERE {id_col} = %s", (event_id,))
    row = cur.fetchone()
    cur.close()
    conn.close()

    if not row or row[0] is None:
        return "No photo found", 404

    return Response(bytes(row[0]), mimetype="image/jpeg")


# ---------------------------------------------------------------------------
# Plate check (triggered by the ESP32's ultrasonic sensor)
# ---------------------------------------------------------------------------
@app.route("/check_plate", methods=["POST"])
def check_plate():
    if not request.data:
        return jsonify({"error": "No image data"}), 400

    np_arr = np.frombuffer(request.data, np.uint8)
    frame = cv2.imdecode(np_arr, cv2.IMREAD_COLOR)
    if frame is None:
        return jsonify({"error": "Invalid image"}), 400

    plate_text = read_plate_text(frame)
    plate_for_db = plate_text if plate_text else "UNKNOWN"

    authorized, driver_name = check_authorized(plate_text)

    photo_bytes = request.data

    if authorized:
        log_authorized_entry(plate_for_db, driver_name, photo_bytes)
    else:
        log_unauthorized_attempt(plate_for_db, photo_bytes)

    print(f"[{'AUTHORIZED' if authorized else 'DENIED'}] plate={plate_for_db} driver={driver_name}")

    return jsonify({
        "authorized": authorized,
        "plate": plate_for_db,
        "name": driver_name,
    }), 200


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5001, threaded=True)