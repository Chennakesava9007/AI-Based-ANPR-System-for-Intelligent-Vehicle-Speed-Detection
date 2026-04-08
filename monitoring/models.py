from django.db import models

VEHICLE_TYPES = (
    ('Car', 'Car'),
    ('Bike', 'Bike'),
    ('Truck', 'Truck'),
    ('Bus', 'Bus'),
)

class VehicleEntry(models.Model):
    plate_number = models.CharField(max_length=20, db_index=True)
    vehicle_type = models.CharField(max_length=10, choices=VEHICLE_TYPES)
    entry_time = models.DateTimeField()
    exit_time = models.DateTimeField(null=True, blank=True)

    distance_km = models.FloatField(default=1.00) #DISTANCE_KM = 1.00km/hr or 1000m/hr
    avg_speed = models.FloatField(null=True, blank=True)
    speed_limit = models.FloatField(null=True, blank=True)
    status = models.CharField(max_length=20, default="Pending")

    img_entry = models.ImageField(upload_to='evidence/', null=True, blank=True)
    img_exit = models.ImageField(upload_to='evidence/', null=True, blank=True)
    plate_crop_entry = models.ImageField(upload_to='plates/', null=True, blank=True)
    plate_crop_exit = models.ImageField(upload_to='plates/', null=True, blank=True)

    def __str__(self):
        return f"{self.plate_number} - {self.vehicle_type}"


class SystemConfig(models.Model):
    distance_km = models.FloatField(default=1.00, help_text="Distance between Camera A and B in km")
    speed_limit_car = models.FloatField(default=80)
    speed_limit_bike = models.FloatField(default=60)
    speed_limit_truck = models.FloatField(default=50)
    speed_limit_bus = models.FloatField(default=50)

    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return "System Configuration"

    @staticmethod
    def get_config():
        config, created = SystemConfig.objects.get_or_create(id=1)
        return config
