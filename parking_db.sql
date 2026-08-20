-- CREATE TABLE authorized_vehicles (
--     plate_number VARCHAR(10) PRIMARY KEY,
--     driver_name VARCHAR(100) NOT NULL,
--     driver_photo BYTEA,
--     car_photo BYTEA,
--     phone_number VARCHAR(20),
--     authorized_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
--     is_active BOOLEAN DEFAULT TRUE
-- );

-- SELECT * FROM authorized_vehicles;

-- CREATE TABLE parking_record (
--     record_id SERIAL PRIMARY KEY,
--     plate_number VARCHAR(10) NOT NULL,
--     driver_name VARCHAR(100) NOT NULL,
--     license_at_entry_photo BYTEA,
--     entry_time TIMESTAMP DEFAULT CURRENT_TIMESTAMP,

--     FOREIGN KEY (plate_number)
--         REFERENCES authorized_vehicles(plate_number)
-- );

-- SELECT * FROM parking_record;

-- CREATE TABLE unauthorized_visited_vehicles (
--     visiting_id SERIAL PRIMARY KEY,
--     plate_number VARCHAR(10) NOT NULL,
--     license_at_entry_photo BYTEA,
--     tried_entry_time TIMESTAMP DEFAULT CURRENT_TIMESTAMP
-- );

-- SELECT * FROM unauthorized_visited_vehicles;