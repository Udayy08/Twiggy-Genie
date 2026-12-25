import math
import tempfile
import unittest
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.models.catalog import Restaurant
from app.services.eta_service import (
    calculate_delivery_eta_minutes,
    get_city_centroid,
    haversine_distance_km,
)


class TestEtaService(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        db_path = Path(self.temp_dir.name) / "test_eta.db"
        self.engine = create_engine(
            f"sqlite:///{db_path}",
            connect_args={"check_same_thread": False},
        )
        self.SessionLocal = sessionmaker(
            bind=self.engine,
            autoflush=False,
            autocommit=False,
        )
        Base.metadata.create_all(bind=self.engine)
        self.db = self.SessionLocal()
        self.db.add_all(
            [
                Restaurant(
                    id="R1",
                    name="A",
                    city="Bengaluru",
                    cuisine="South Indian",
                    description="",
                    lat=12.90,
                    lng=77.50,
                    rating=4.5,
                    open_hours="10:00-22:00",
                    is_open=True,
                    price_band=2,
                ),
                Restaurant(
                    id="R2",
                    name="B",
                    city="Bengaluru",
                    cuisine="North Indian",
                    description="",
                    lat=13.00,
                    lng=77.70,
                    rating=4.2,
                    open_hours="10:00-22:00",
                    is_open=True,
                    price_band=2,
                ),
            ]
        )
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()
        self.temp_dir.cleanup()

    def test_city_centroid_calculation(self):
        lat, lng = get_city_centroid(self.db, "Bengaluru")
        self.assertAlmostEqual(lat, 12.95, places=6)
        self.assertAlmostEqual(lng, 77.60, places=6)

    def test_city_centroid_case_insensitive_lookup(self):
        lat, lng = get_city_centroid(self.db, "  bEnGaLuRu ")
        self.assertAlmostEqual(lat, 12.95, places=6)
        self.assertAlmostEqual(lng, 77.60, places=6)

    def test_city_centroid_missing_city_raises(self):
        with self.assertRaises(ValueError):
            get_city_centroid(self.db, "Chennai")
        with self.assertRaises(ValueError):
            get_city_centroid(self.db, "   ")

    def test_haversine_identical_coordinates_is_zero(self):
        dist = haversine_distance_km(12.9716, 77.5946, 12.9716, 77.5946)
        self.assertEqual(dist, 0.0)

    def test_haversine_known_coordinates(self):
        # 1 degree of latitude at equator is ~111.195 km
        dist = haversine_distance_km(0.0, 0.0, 1.0, 0.0)
        self.assertAlmostEqual(dist, 111.195, delta=0.1)

    def test_eta_calculation_rounds_up(self):
        # Same coordinates => distance 0 => 12 + 5 + 0 = 17
        eta_zero = calculate_delivery_eta_minutes(
            min_prep_minutes=12,
            user_lat=12.95,
            user_lng=77.60,
            restaurant_lat=12.95,
            restaurant_lng=77.60,
        )
        self.assertEqual(eta_zero, 17)

        # Positive distance => verify rounded-up integer ETA
        dist = haversine_distance_km(12.95, 77.60, 13.00, 77.60)
        expected = math.ceil(12 + 5 + ((dist * 1.3) / 25.0) * 60.0)
        eta_nonzero = calculate_delivery_eta_minutes(
            min_prep_minutes=12,
            user_lat=12.95,
            user_lng=77.60,
            restaurant_lat=13.00,
            restaurant_lng=77.60,
        )
        self.assertEqual(eta_nonzero, expected)
        self.assertIsInstance(eta_nonzero, int)

    def test_invalid_coordinates_raise(self):
        invalid_pairs = [
            (91.0, 77.6),
            (-91.0, 77.6),
            (12.9, 181.0),
            (12.9, -181.0),
            (float("nan"), 77.6),
            (12.9, float("inf")),
        ]
        for lat, lng in invalid_pairs:
            with self.subTest(lat=lat, lng=lng):
                with self.assertRaises(ValueError):
                    haversine_distance_km(lat, lng, 12.95, 77.60)

    def test_invalid_configuration_values_raise(self):
        with self.assertRaises(ValueError):
            calculate_delivery_eta_minutes(-1, 12.95, 77.60, 12.95, 77.60)
        with self.assertRaises(ValueError):
            calculate_delivery_eta_minutes(10, 12.95, 77.60, 12.95, 77.60, detour_factor=0)
        with self.assertRaises(ValueError):
            calculate_delivery_eta_minutes(10, 12.95, 77.60, 12.95, 77.60, avg_speed_kmh=-5)
        with self.assertRaises(ValueError):
            calculate_delivery_eta_minutes(10, 12.95, 77.60, 12.95, 77.60, dispatch_buffer_minutes=-1)


    def test_haversine_identical_and_antipodal_coordinates(self):
        self.assertEqual(haversine_distance_km(12.9716, 77.5946, 12.9716, 77.5946), 0.0)
        antipodal = haversine_distance_km(0.0, 0.0, 0.0, 180.0)
        self.assertAlmostEqual(antipodal, math.pi * 6371.0, places=4)

    def test_invalid_non_integer_prep_and_dispatch_buffer_raise(self):
        for bad_val in (True, False, 12.5, "10"):
            with self.subTest(bad_val=bad_val):
                with self.assertRaises(ValueError):
                    calculate_delivery_eta_minutes(bad_val, 12.95, 77.60, 12.95, 77.60)
                with self.assertRaises(ValueError):
                    calculate_delivery_eta_minutes(
                        10,
                        12.95,
                        77.60,
                        12.95,
                        77.60,
                        dispatch_buffer_minutes=bad_val,
                    )


if __name__ == "__main__":
    unittest.main()
