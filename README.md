# 🚗 Smart Parking Management System

![Project Status](https://img.shields.io/badge/Status-Active-success)
![Hardware](https://img.shields.io/badge/Hardware-ESP32--CAM-blue)
![Backend](https://img.shields.io/badge/Backend-Flask_|_PostgreSQL-lightgrey)
![AI](https://img.shields.io/badge/AI-YOLOv5_|_EasyOCR-orange)

An automated, dual-node smart parking gate system designed to detect approaching vehicles, read their license plates using computer vision, and automatically grant or deny access based on a registered database.

This project was specifically tuned for **Ethiopian license plates**, utilizing custom image cropping and OpenCV preprocessing to handle complex plate layouts and scripts.

---

## 📖 Overview

The architecture is divided into two distinct components:

1. **The Edge Node (ESP32-CAM):** Handles physical hardware interfacing. It continuously streams a live video feed, uses an ultrasonic sensor to detect approaching cars, and physically operates the servo gate and indicator LEDs.
2. **The PC Backend Server (Flask):** Acts as the brain. It receives image frames from the ESP32, runs heavy machine learning pipelines (YOLOv5 bounding box detection + EasyOCR text extraction), cross-references the result with a PostgreSQL database, and sends a simple authorize/deny signal back to the edge node.

---

## ✨ Features

- **Real-Time Video Feed:** Continuous live stream from the ESP32-CAM visible on the web dashboard.
- **Automated Plate Recognition (ALPR):** YOLOv5 isolates the license plate, and OpenCV dynamically crops the image to focus on specific regions (e.g., ignoring Amharic region codes) before EasyOCR reads the text.
- **Database Management:** Full PostgreSQL integration to track `authorized_vehicles`, `parking_record` (authorized entries), and `unauthorized_visited_vehicles`.
- **Web Dashboard:** A responsive Flask UI to register new vehicles (with car/driver photos), toggle access rights, and view historical entry logs.
- **Hardware Integration:** Ultrasonic triggering with configurable distance thresholds and servo-motor gate actuation.

---

## 🛠️ Hardware Architecture

### Components Used:

- **Microcontroller:** AI-Thinker ESP32-CAM (with OV2640 camera module)
- **Distance Sensor:** HC-SR04 Ultrasonic Sensor
- **Actuator:** SG90 / MG996R Servo Motor
- **Indicators:** 1x Green LED, 1x Red LED (with 220Ω/330Ω resistors)
- **Power Supply:** **CRITICAL:** A dedicated 5V power supply for the Servo motor. Do not power the servo directly from the ESP32-CAM to prevent voltage brownouts.

### Pin Mapping (ESP32-CAM):

| Component           | ESP32 Pin | Note                                                            |
| :------------------ | :-------- | :-------------------------------------------------------------- |
| **Ultrasonic TRIG** | GPIO 13   | Output                                                          |
| **Ultrasonic ECHO** | GPIO 15   | Input                                                           |
| **Servo Motor**     | GPIO 14   | PWM Output (Requires independent 5V power)                      |
| **Green LED**       | GPIO 2    | Authorized indicator                                            |
| **Red LED**         | GPIO 12   | Denied indicator (Careful: Strapping pin, use plain LED to GND) |

---

## 💻 Software Stack

- **Backend:** Python 3.x, Flask, Werkzeug
- **Database:** PostgreSQL (with `psycopg2-binary`)
- **Computer Vision:** OpenCV (`opencv-python`), YOLOv5 (`yolov5`, `torch`), EasyOCR
- **Embedded C++:** Arduino IDE, `esp_camera`, `ESP32Servo`, `ArduinoJson`

---

## ⚙️ Installation & Setup

### 1. Database Setup (PostgreSQL)

1. Install PostgreSQL.
2. Create a database named `parking_db`.
3. Create the required tables (`authorized_vehicles`, `parking_record`, `unauthorized_visited_vehicles`).

### 2. Python Backend Setup

1. Clone the repository and navigate to the PC server folder.
2. Install the required Python dependencies:
   ```bash
   pip install flask opencv-python easyocr psycopg2-binary numpy yolov5 python-dotenv torch torchvision
   ```
3. Create a `.env` file in the same directory as the script with your database credentials:
   ```env
   DB_HOST=localhost
   DB_PORT=5432
   DB_NAME=parking_db
   DB_USER=postgres
   DB_PASSWORD=your_secure_password
   ```
4. Run the server:
   ```bash
   python parking_server.py
   ```
   _The server will run on `http://0.0.0.0:5001`. The first run will automatically download the YOLOv5 and EasyOCR weights._

### 3. ESP32-CAM Setup

1. Open `esp32_parking.ino` in the Arduino IDE.
2. Install required libraries via Library Manager: `ArduinoJson`, `ESP32Servo`.
3. Update the Wi-Fi credentials in the code:
   ```cpp
   const char* ssid     = "YOUR_WIFI_SSID";
   const char* password = "YOUR_WIFI_PASSWORD";
   ```
4. Update the IP address to match the PC running your Flask server:
   ```cpp
   const char* uploadUrl = "http://YOUR_SERVER_IP:5001/upload";
   const char* checkPlateUrl = "http://YOUR_SERVER_IP:5001/check_plate";
   ```
5. Compile and upload to the ESP32-CAM (using an FTDI programmer or ESP32-CAM-MB).

---

## ⚠️ Important Troubleshooting Notes

### Servo Motor Brownouts

If the ESP32 restarts immediately after recognizing a license plate, the servo is drawing too much current. **You must power the servo using a separate 5V battery pack or adapter.** Ensure you connect the ground (GND) of the external power supply to the ESP32-CAM's GND pin to complete the PWM circuit.

### PWM Timer Conflicts

The ESP32 camera library and the servo library both utilize internal hardware timers. The `ESP32Servo` library must explicitly allocate free timers in `setup()` to prevent conflicts:

```cpp
ESP32PWM::allocateTimer(0);
ESP32PWM::allocateTimer(1);
ESP32PWM::allocateTimer(2);
ESP32PWM::allocateTimer(3);
gateServo.setPeriodHertz(50);
```

### Region-Specific OCR (Ethiopian Plates)

Standard YOLOv5/EasyOCR pipelines struggle with multi-line, multi-language plates. To optimize for Ethiopian plates (AAA000 format), the Python script physically crops the sides of the bounding box to isolate the core alphanumeric string, filtering out regional Amharic text and stacked class numbers.
