#include <WiFi.h>
#include <HTTPClient.h>
#include <ArduinoJson.h>   // Install via Library Manager: "ArduinoJson" by Benoit Blanchon
#include <ESP32Servo.h>    // Install via Library Manager: "ESP32Servo"
#include "esp_camera.h"

// ---------------------------------------------------------------------------
// Wi-Fi credentials
// ---------------------------------------------------------------------------
const char* ssid     = "*******";
const char* password = "*********";

// Your PC's Flask server for this project (port 5001)
const char* uploadUrl = "http://<PC_LOCAL_IP>:5001/upload";       // continuous live-feed frames
const char* checkPlateUrl = "http://<PC_LOCAL_IP>:5001/check_plate"; // triggered plate check

// ---------------------------------------------------------------------------
// AI-Thinker OV2640 Pin definitions
// ---------------------------------------------------------------------------
#define PWDN_GPIO_NUM     32
#define RESET_GPIO_NUM    -1
#define XCLK_GPIO_NUM      0
#define SIOD_GPIO_NUM     26
#define SIOC_GPIO_NUM     27
#define Y9_GPIO_NUM       35
#define Y8_GPIO_NUM       34
#define Y7_GPIO_NUM       39
#define Y6_GPIO_NUM       36
#define Y5_GPIO_NUM       21
#define Y4_GPIO_NUM       19
#define Y3_GPIO_NUM       18
#define Y2_GPIO_NUM        5
#define VSYNC_GPIO_NUM    25
#define HREF_GPIO_NUM     23
#define PCLK_GPIO_NUM     22

// ---------------------------------------------------------------------------
// Free GPIOs used for this project's peripherals
// ---------------------------------------------------------------------------
#define TRIG_PIN     13
#define ECHO_PIN     15
#define SERVO_PIN    14
#define GREEN_LED    2
#define RED_LED      12   // caution: strapping pin - a plain LED+resistor to GND is fine

Servo gateServo;

const int DISTANCE_THRESHOLD_CM = 15;   // car must be closer than this to trigger a check
const unsigned long COOLDOWN_MS = 8000; // ignore new triggers for this long after a check
unsigned long lastTriggerTime = 0;

const unsigned long STREAM_INTERVAL_MS = 200;  // how often to send a frame for the live feed
unsigned long lastStreamTime = 0;

const int SERVO_CLOSED_ANGLE = 0;
const int SERVO_OPEN_ANGLE   = 90;
const unsigned long GATE_OPEN_MS = 5000;  // how long the gate stays open
const unsigned long LED_ON_MS    = 5000;  // how long the red LED stays on for a denial

void connectWiFi() {
    WiFi.begin(ssid, password);
    Serial.print("Connecting to Wi-Fi");
    unsigned long start = millis();
    while (WiFi.status() != WL_CONNECTED) {
        delay(500);
        Serial.print(".");
        if (millis() - start > 20000) {
            Serial.println("\nWiFi connect timed out, retrying...");
            WiFi.disconnect();
            WiFi.begin(ssid, password);
            start = millis();
        }
    }
    Serial.println("\nWiFi connected!");
    Serial.print("IP address: ");
    Serial.println(WiFi.localIP());
}

void setupCamera() {
    camera_config_t config;
    config.ledc_channel = LEDC_CHANNEL_0;
    config.ledc_timer   = LEDC_TIMER_0;
    config.pin_d0       = Y2_GPIO_NUM;
    config.pin_d1       = Y3_GPIO_NUM;
    config.pin_d2       = Y4_GPIO_NUM;
    config.pin_d3       = Y5_GPIO_NUM;
    config.pin_d4       = Y6_GPIO_NUM;
    config.pin_d5       = Y7_GPIO_NUM;
    config.pin_d6       = Y8_GPIO_NUM;
    config.pin_d7       = Y9_GPIO_NUM;
    config.pin_xclk     = XCLK_GPIO_NUM;
    config.pin_pclk     = PCLK_GPIO_NUM;
    config.pin_vsync    = VSYNC_GPIO_NUM;
    config.pin_href     = HREF_GPIO_NUM;
    config.pin_sscb_sda = SIOD_GPIO_NUM;
    config.pin_sscb_scl = SIOC_GPIO_NUM;
    config.pin_pwdn     = PWDN_GPIO_NUM;
    config.pin_reset    = RESET_GPIO_NUM;
    config.xclk_freq_hz = 20000000;
    config.pixel_format = PIXFORMAT_JPEG;
    config.frame_size   = FRAMESIZE_SVGA;   // 800x600 - higher res helps plate OCR
    config.jpeg_quality  = 10;              // lower number = higher quality
    config.fb_count      = 1;

    esp_err_t err = esp_camera_init(&config);
    if (err != ESP_OK) {
        Serial.printf("Camera init failed with error 0x%x\n", err);
        while (1) { delay(1000); }
    }
    Serial.println("Camera initialized successfully!");
}

long readDistanceCM() {
    digitalWrite(TRIG_PIN, LOW);
    delayMicroseconds(2);
    digitalWrite(TRIG_PIN, HIGH);
    delayMicroseconds(10);
    digitalWrite(TRIG_PIN, LOW);

    long duration = pulseIn(ECHO_PIN, HIGH, 30000);  // 30ms timeout (~5m range)
    if (duration == 0) return -1;  // no echo received

    return duration * 0.034 / 2;  // convert to cm
}

void openGateGreen() {
    digitalWrite(GREEN_LED, HIGH);
    gateServo.write(SERVO_OPEN_ANGLE);
    delay(GATE_OPEN_MS);
    gateServo.write(SERVO_CLOSED_ANGLE);
    digitalWrite(GREEN_LED, LOW);
}

void denyRed() {
    digitalWrite(RED_LED, HIGH);
    delay(LED_ON_MS);
    digitalWrite(RED_LED, LOW);
}

void sendStreamFrame(camera_fb_t *fb) {
    if (WiFi.status() != WL_CONNECTED) return;

    HTTPClient http;
    http.begin(uploadUrl);
    http.addHeader("Content-Type", "image/jpeg");
    http.setTimeout(3000);
    http.POST(fb->buf, fb->len);
    http.end();
}

void checkPlate(camera_fb_t *fb) {
    if (WiFi.status() != WL_CONNECTED) {
        Serial.println("WiFi disconnected, skipping check");
        return;
    }

    HTTPClient http;
    http.begin(checkPlateUrl);
    http.addHeader("Content-Type", "image/jpeg");
    http.setTimeout(15000);  // OCR + DB lookup can take a few seconds

    int httpResponseCode = http.POST(fb->buf, fb->len);

    if (httpResponseCode == 200) {
        String response = http.getString();
        Serial.println("Server response: " + response);

        StaticJsonDocument<256> doc;
        DeserializationError err = deserializeJson(doc, response);

        if (!err) {
            bool authorized = doc["authorized"];
            const char* plate = doc["plate"] | "UNKNOWN";
            const char* name = doc["name"] | "N/A";

            Serial.printf("Plate: %s | Authorized: %s | Name: %s\n",
                          plate, authorized ? "YES" : "NO", name);

            if (authorized) {
                openGateGreen();
            } else {
                denyRed();
            }
        } else {
            Serial.println("Failed to parse JSON response");
        }
    } else {
        Serial.printf("POST failed, code: %d\n", httpResponseCode);
    }

    http.end();
}

void setup() {
    Serial.begin(115200);
    delay(1000);

    pinMode(TRIG_PIN, OUTPUT);
    pinMode(ECHO_PIN, INPUT);
    pinMode(GREEN_LED, OUTPUT);
    pinMode(RED_LED, OUTPUT);
    digitalWrite(GREEN_LED, LOW);
    digitalWrite(RED_LED, LOW);

    gateServo.attach(SERVO_PIN);
    gateServo.write(SERVO_CLOSED_ANGLE);

    connectWiFi();
    setupCamera();

    Serial.println("Ready - waiting for a car...");
}

void loop() {
    if (WiFi.status() != WL_CONNECTED) {
        connectWiFi();
    }

    unsigned long now = millis();

    // Continuous live feed - send a frame at a steady interval
    bool timeToStream = (now - lastStreamTime) >= STREAM_INTERVAL_MS;

    long distance = readDistanceCM();
    bool cooldownExpired = (now - lastTriggerTime) > COOLDOWN_MS;
    bool carDetected = (distance > 0 && distance < DISTANCE_THRESHOLD_CM && cooldownExpired);

    if (timeToStream || carDetected) {
        camera_fb_t *fb = esp_camera_fb_get();
        if (!fb) {
            Serial.println("Camera capture failed");
            delay(100);
            return;
        }

        if (timeToStream) {
            lastStreamTime = now;
            sendStreamFrame(fb);
        }

        if (carDetected) {
            Serial.printf("Car detected at %ld cm - checking plate...\n", distance);
            lastTriggerTime = now;
            checkPlate(fb);  // uses the same frame - avoids a second capture
        }

        esp_camera_fb_return(fb);
    }

    delay(50);
}
