"""
Smart Parking System - PC server

Receives a captured frame from the ESP32-CAM (sent when the ultrasonic
sensor detects a car), locates and reads the license plate, checks it
against a PostgreSQL table of authorized vehicles, logs the event with a
timestamped photo, and responds with an authorization decision that the
ESP32 uses to open the servo/gate and light the correct LED.

Install dependencies:
    pip install flask opencv-python easyocr psycopg2-binary numpy yolov5

Run:
    python parking_server.py
"""

import os
import re

import cv2
import numpy as np
import psycopg2
from flask import Flask, request, jsonify
from dotenv import load_dotenv

load_dotenv()

app = Flask(__name__)


def get_connection():
    return psycopg2.connect(**DB_CONFIG)

# ---------------------------------------------------------------------------
# PostgreSQL connection - update to match your existing database
# ---------------------------------------------------------------------------
DB_CONFIG = {
    "host": os.getenv("DB_HOST"),
    "port": int(os.getenv("DB_PORT", 5432)),
    "dbname": os.getenv("DB_NAME"),
    "user": os.getenv("DB_USER"),
    "password": os.getenv("DB_PASSWORD"),
}


# ---------------------------------------------------------------------------
# Pretrained license plate detector (YOLOv5, fine-tuned specifically for
# plate detection) + EasyOCR for reading the text - both loaded once at
# startup. First run downloads the weights automatically.
# ---------------------------------------------------------------------------
print("Loading license plate detector...")
import yolov5
plate_model = yolov5.load("keremberke/yolov5s-license-plate")
plate_model.conf = 0.7     # confidence threshold - raise if you get false positives
plate_model.iou = 0.45
plate_model.max_det = 1    # we only care about the single best plate per frame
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

    # max_det=1 means at most one row, but be defensive anyway
    best = predictions[predictions[:, 4].argmax()]
    x1, y1, x2, y2 = [int(v) for v in best[:4]]

    x1, y1 = max(0, x1), max(0, y1)
    x2, y2 = min(image.shape[1], x2), min(image.shape[0], y2)

    if x2 <= x1 or y2 <= y1:
        return None

    return image[y1:y2, x1:x2]


def read_plate_text(image):
    """Locate the plate (if possible) and OCR it. Falls back to OCR-ing
    the whole frame if no clean detection was found."""
    crop = locate_plate(image)
    target = crop if crop is not None else image

    results = reader.readtext(target)
    if not results:
        return None

    raw_text = "".join([r[1] for r in results])
    clean_text = re.sub(r"[^A-Za-z0-9]", "", raw_text).upper()

    # plate_number columns are VARCHAR(10) in your schema - truncate to fit
    clean_text = clean_text[:10]

    return clean_text if clean_text else None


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

    # request.data is already the raw JPEG bytes sent by the ESP32 -
    # store those directly, no need to re-encode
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