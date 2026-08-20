import os
import re

import cv2
import numpy as np
import psycopg2
from flask import Flask, request, jsonify, Response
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
# Pretrained license plate detector (YOLOv5, fine-tuned specifically for
# plate detection) + EasyOCR for reading the text - both loaded once at
# startup. First run downloads the weights automatically.
# ---------------------------------------------------------------------------
print("Loading license plate detector...")
import yolov5
import torch
from yolov5.models.yolo import DetectionModel

# PyTorch 2.6+ defaults torch.load to weights_only=True for security, which
# the (older, unmaintained) yolov5 package doesn't account for. We trust this
# specific model class from a known source, so explicitly allow it.
torch.serialization.add_safe_globals([DetectionModel])

plate_model = yolov5.load("keremberke/yolov5s-license-plate")
plate_model.conf = 0.4     # confidence threshold - raise if you get false positives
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


@app.route("/register", methods=["GET"])
def register_form():
    return '''
    <!DOCTYPE html>
    <html>
    <head>
        <title>Register Authorized Vehicle</title>
        <meta name="viewport" content="width=device-width, initial-scale=1">
        <style>
            body { background:#111; color:#fff; font-family:sans-serif; text-align:center; padding:20px; }
            form { max-width:400px; margin:0 auto; text-align:left; }
            label { display:block; margin-top:12px; margin-bottom:4px; }
            input { width:100%; padding:8px; border-radius:6px; border:none; box-sizing:border-box; }
            button { margin-top:20px; width:100%; padding:12px; background:#00ffcc; border:none;
                     border-radius:8px; font-size:1em; font-weight:bold; }
            a { color:#00ffcc; }
        </style>
    </head>
    <body>
        <h2>Register Authorized Vehicle</h2>
        <form action="/register" method="POST" enctype="multipart/form-data">
            <label>Plate Number (max 10 chars)</label>
            <input type="text" name="plate_number" maxlength="10" required>

            <label>Driver Name</label>
            <input type="text" name="driver_name" required>

            <label>Phone Number</label>
            <input type="text" name="phone_number">

            <label>Driver Photo</label>
            <input type="file" name="driver_photo" accept="image/*" capture="environment">

            <label>Car Photo</label>
            <input type="file" name="car_photo" accept="image/*" capture="environment">

            <button type="submit">Register Vehicle</button>
        </form>
        <p><a href="/vehicles">View registered vehicles</a></p>
    </body>
    </html>
    '''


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

    return f'''
    <!DOCTYPE html>
    <html>
    <body style="background:#111; color:#fff; font-family:sans-serif; text-align:center; padding-top:60px;">
        <h2>&#9989; {plate_number} registered for {driver_name}</h2>
        <p><a href="/register" style="color:#00ffcc;">Register another</a> &nbsp;|&nbsp;
           <a href="/vehicles" style="color:#00ffcc;">View all vehicles</a></p>
    </body>
    </html>
    '''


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
    rows = cur.fetchall()
    cur.close()
    conn.close()

    rows_html = ""
    for plate, name, phone, is_active, has_driver_photo, has_car_photo in rows:
        status = "Active" if is_active else "Inactive"
        status_color = "#00ffcc" if is_active else "#ff4444"
        driver_img = f'<img src="/photo/{plate}/driver" height="60">' if has_driver_photo else "-"
        car_img = f'<img src="/photo/{plate}/car" height="60">' if has_car_photo else "-"
        toggle_label = "Deactivate" if is_active else "Activate"

        rows_html += f'''
        <tr>
            <td>{plate}</td>
            <td>{name}</td>
            <td>{phone or "-"}</td>
            <td>{driver_img}</td>
            <td>{car_img}</td>
            <td style="color:{status_color};">{status}</td>
            <td>
                <form action="/vehicles/{plate}/toggle" method="POST">
                    <button type="submit">{toggle_label}</button>
                </form>
            </td>
        </tr>
        '''

    return f'''
    <!DOCTYPE html>
    <html>
    <head>
        <title>Registered Vehicles</title>
        <meta name="viewport" content="width=device-width, initial-scale=1">
        <style>
            body {{ background:#111; color:#fff; font-family:sans-serif; padding:20px; }}
            table {{ width:100%; border-collapse:collapse; }}
            th, td {{ border-bottom:1px solid #333; padding:8px; text-align:left; font-size:0.9em; }}
            button {{ background:#00ffcc; border:none; border-radius:6px; padding:6px 10px; cursor:pointer; }}
            a {{ color:#00ffcc; }}
        </style>
    </head>
    <body>
        <h2>Registered Vehicles</h2>
        <p><a href="/register">+ Register a new vehicle</a></p>
        <table>
            <tr><th>Plate</th><th>Driver</th><th>Phone</th><th>Driver Photo</th><th>Car Photo</th><th>Status</th><th></th></tr>
            {rows_html}
        </table>
    </body>
    </html>
    '''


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
    return list_vehicles()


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