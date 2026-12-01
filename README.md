
# Smart Parking Management System

An AI-powered smart parking system using ESP32-CAM, computer vision and automatic license plate recognition. The system recognizes Ethiopian license plates and automatically grants or denies vehicle access based on a registered database.

## Features

- Real-time video streaming from ESP32-CAM.
- License plate detection using YOLOv5 and OpenCV.
- Ethiopian license plate recognition using EasyOCR.
- Automatic gate control using a servo motor.
- Vehicle detection using an ultrasonic sensor.
- Web dashboard for vehicle registration and access management.
- Authorized and unauthorized vehicle entry records.

## Tech Stack

<p>
  <img src="https://skillicons.dev/icons?i=python,flask,opencv,pytorch,postgres,arduino,cpp" />
</p>

## Hardware

- ESP32-CAM
- HC-SR04 Ultrasonic Sensor
- Servo Motor
- Red and Green LEDs
- External 5V Power Supply

## Installation

```bash
pip install flask opencv-python easyocr psycopg2-binary numpy yolov5 python-dotenv torch torchvision
```

Create a PostgreSQL database named `parking_db` and configure the database credentials in a `.env` file.

## How to Run

```bash
python parking_server.py
```

Configure the Wi-Fi credentials and server IP address in `esp32_parking.ino` and upload it to the ESP32-CAM.

Open `http://localhost:5001` to access the web dashboard.

## Project Objective

To automate parking access management using artificial intelligence, computer vision and embedded systems, with a focus on Ethiopian license plate recognition.
