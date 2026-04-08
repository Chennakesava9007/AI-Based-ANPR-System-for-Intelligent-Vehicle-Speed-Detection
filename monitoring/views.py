import base64, io, os, uuid
from datetime import timedelta
import numpy as np
import cv2
from PIL import Image

from django.conf import settings
from django.shortcuts import render, get_object_or_404
from django.http import JsonResponse, HttpResponseBadRequest, HttpResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.db.models.functions import TruncDate
from django.contrib.auth.decorators import login_required

from reportlab.pdfgen import canvas
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from .models import SystemConfig
from .models import VehicleEntry
from .ai_utils import detect_vehicle_type, detect_plate_and_ocr, VEHICLE_SPEED_LIMITS

DISTANCE_KM = 1.00  # 1.00 km/hr demo distance

# ----------------------------
# Helpers
# ----------------------------

def _b64_to_bgr(data_uri: str):
    """Decode base64 image data to OpenCV BGR array."""
    try:
        _, b64 = data_uri.split(",", 1)
        raw = base64.b64decode(b64)
        pil = Image.open(io.BytesIO(raw)).convert("RGB")
        arr = np.array(pil)[:, :, ::-1]  # RGB → BGR
        return arr
    except Exception:
        return None


def _save_image(np_bgr, subfolder="evidence"):
    """Save numpy BGR image to MEDIA_ROOT/subfolder and return relative path."""
    os.makedirs(os.path.join(settings.MEDIA_ROOT, subfolder), exist_ok=True)
    filename = f"{subfolder}/{uuid.uuid4().hex}.jpg"
    cv2.imwrite(os.path.join(settings.MEDIA_ROOT, filename), np_bgr)
    return filename


# ----------------------------
# Pages (login required)
# ----------------------------

@login_required
def camera_a_page(request):
    return render(request, "cameraA.html")


@login_required
def camera_b_page(request):
    return render(request, "cameraB.html")


@login_required
def dashboard(request):
    total = VehicleEntry.objects.count()
    overspeed = VehicleEntry.objects.filter(status="Overspeed").count()  # ← FIXED
    safe = VehicleEntry.objects.filter(status="Safe").count()
    open_trips = VehicleEntry.objects.filter(exit_time__isnull=True).count()

    # vehicle type counts
    by_type = (
        VehicleEntry.objects.values("vehicle_type")
        .annotate(c=Count("id"))
        .order_by()
    )
    type_labels = [x["vehicle_type"] or "car" for x in by_type]
    type_counts = [x["c"] for x in by_type]

    # 7-day trend
    since = timezone.now().date() - timedelta(days=6)
    trend = (
        VehicleEntry.objects.filter(entry_time__date__gte=since)
        .annotate(day=TruncDate("entry_time"))
        .values("day")
        .annotate(
            total=Count("id"),
            os_count=Count("id", filter=Q(status="Overspeed")),  # ← FIXED
        )
        .order_by("day")
    )

    # build arrays
    days, totals, over = [], [], []
    for i in range(7):
        d = since + timedelta(days=i)
        row = next((t for t in trend if t["day"] == d), None)
        days.append(d.strftime("%b %d"))
        totals.append(row["total"] if row else 0)
        over.append(row["os_count"] if row else 0)

    return render(
        request,
        "dashboard.html",
        {
            "kpi_total": total,
            "kpi_overspeed": overspeed,
            "kpi_safe": safe,
            "kpi_open": open_trips,
            "type_labels": type_labels,
            "type_counts": type_counts,
            "days": days,
            "totals": totals,
            "over": over,
        },
    )


@login_required
def violations_list(request):
    if request.method == "POST":
        ids = request.POST.getlist("delete_ids")
        if ids:
            VehicleEntry.objects.filter(id__in=ids).delete()

    q = request.GET.get("q", "").strip().upper()
    status = request.GET.get("status", "")
    vtype = request.GET.get("type", "")

    qs = VehicleEntry.objects.all().order_by("-entry_time")
    if q:
        qs = qs.filter(plate_number__icontains=q)
    if status:
        qs = qs.filter(status=status)
    if vtype:
        qs = qs.filter(vehicle_type=vtype)

    paginator = Paginator(qs, 10)
    page_obj = paginator.get_page(request.GET.get("page"))

    vehicle_types = ["Car", "Bike", "Truck", "Bus"]  # ✅ Added

    return render(
        request,
        "violations.html",
        {
            "page_obj": page_obj,
            "q": q,
            "status_filter": status,
            "type_filter": vtype,
            "vehicle_types": vehicle_types,  # ✅ Added
        },
    )


# ----------------------------
# API endpoints (camera captures)
# ----------------------------

@csrf_exempt
def capture_a(request):
    if not request.user.is_authenticated:
        return JsonResponse({"ok": False, "msg": "auth_required"}, status=403)
    if request.method != "POST":
        return HttpResponseBadRequest("POST only")

    img_uri = request.POST.get("frame")
    bgr = _b64_to_bgr(img_uri)
    if bgr is None:
        return JsonResponse({"ok": False, "msg": "bad image"})

    vtype = detect_vehicle_type(bgr) or "Car"
    plate_text, plate_crop = detect_plate_and_ocr(bgr)
    if not plate_text:
        return JsonResponse({"ok": False, "msg": "plate_not_found"})

    # Load config
    config = SystemConfig.get_config()

    # Dynamic speed limit based on vehicle type
    if vtype == "Car":
        speed_limit = config.speed_limit_car
    elif vtype == "Bike":
        speed_limit = config.speed_limit_bike
    elif vtype == "Truck":
        speed_limit = config.speed_limit_truck
    elif vtype == "Bus":
        speed_limit = config.speed_limit_bus
    else:
        speed_limit = config.speed_limit_car  # fallback

    entry_img_path = _save_image(bgr, "evidence")
    plate_img_path = _save_image(plate_crop, "plates") if plate_crop is not None else None

    ve = VehicleEntry.objects.create(
        plate_number=plate_text,
        vehicle_type=vtype,
        entry_time=timezone.now(),
        distance_km=config.distance_km,   # ← dynamic
        speed_limit=speed_limit,          # ← dynamic
        img_entry=entry_img_path,
        plate_crop_entry=plate_img_path,
    )

    return JsonResponse({
        "ok": True,
        "plate": plate_text,
        "vehicle_type": vtype,
        "speed_limit": speed_limit,
        "entry_time": ve.entry_time.isoformat(),
    })


@csrf_exempt
def capture_b(request):
    if not request.user.is_authenticated:
        return JsonResponse({"ok": False, "msg": "auth_required"}, status=403)
    if request.method != "POST":
        return HttpResponseBadRequest("POST only")

    img_uri = request.POST.get("frame")
    bgr = _b64_to_bgr(img_uri)
    if bgr is None:
        return JsonResponse({"ok": False, "msg": "bad image"})

    plate_text, plate_crop = detect_plate_and_ocr(bgr)
    if not plate_text:
        return JsonResponse({"ok": False, "msg": "plate_not_found"})

    try:
        ve = VehicleEntry.objects.filter(
            plate_number=plate_text,
            exit_time__isnull=True
        ).latest("entry_time")
    except VehicleEntry.DoesNotExist:
        return JsonResponse({"ok": False, "msg": "no_entry_for_plate"})

    # Load config
    config = SystemConfig.get_config()

    # Dynamic speed limit
    if ve.vehicle_type == "Car":
        speed_limit = config.speed_limit_car
    elif ve.vehicle_type == "Bike":
        speed_limit = config.speed_limit_bike
    elif ve.vehicle_type == "Truck":
        speed_limit = config.speed_limit_truck
    elif ve.vehicle_type == "Bus":
        speed_limit = config.speed_limit_bus
    else:
        speed_limit = config.speed_limit_car

    exit_img_path = _save_image(bgr, "evidence")
    plate_img_path = _save_image(plate_crop, "plates") if plate_crop is not None else None

    ve.img_exit = exit_img_path
    ve.plate_crop_exit = plate_img_path
    ve.exit_time = timezone.now()

    dt_hours = (ve.exit_time - ve.entry_time).total_seconds() / 3600.0
    ve.avg_speed = round(ve.distance_km / dt_hours, 2) if dt_hours > 0 else 0

    ve.speed_limit = speed_limit
    ve.status = "Overspeed" if ve.avg_speed > speed_limit else "Safe"
    ve.save()

    return JsonResponse({
        "ok": True,
        "plate": plate_text,
        "vehicle_type": ve.vehicle_type,
        "avg_speed": ve.avg_speed,
        "speed_limit": speed_limit,
        "status": ve.status,
        "entry_time": ve.entry_time.isoformat(),
        "exit_time": ve.exit_time.isoformat(),
        "evidence_entry": ve.img_entry.url if ve.img_entry else None,
        "evidence_exit": ve.img_exit.url if ve.img_exit else None,
        "plate_entry": ve.plate_crop_entry.url if ve.plate_crop_entry else None,
        "plate_exit": ve.plate_crop_exit.url if ve.plate_crop_exit else None,
    })


# ----------------------------
# PDF export (simple format)
# ----------------------------
@login_required
def violation_pdf(request, pk: int):
    ve = get_object_or_404(VehicleEntry, pk=pk)

    response = HttpResponse(content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="violation_{ve.plate_number}_{ve.id}.pdf"'

    c = canvas.Canvas(response, pagesize=A4)
    width, height = A4

    x = 20 * mm
    y = height - 20 * mm

    # Header
    c.setFont("Helvetica-Bold", 18)
    c.drawString(x, y, "Traffic Enforcement Department")
    y -= 10 * mm
    c.setFont("Helvetica", 12)
    c.drawString(x, y, "Violation Report (Average Speed Detection)")
    y -= 8 * mm
    c.line(x, y, width - x, y)
    y -= 10 * mm

    # Write data rows
    def row(label, value):
        nonlocal y
        c.setFont("Helvetica-Bold", 11)
        c.drawString(x, y, f"{label}:")
        c.setFont("Helvetica", 11)
        c.drawString(x + 50 * mm, y, str(value))
        y -= 7 * mm

    row("Plate Number", ve.plate_number)
    row("Vehicle Type", ve.vehicle_type or "-")
    row("Avg Speed (km/h)", ve.avg_speed or "-")
    row("Speed Limit (km/h)", ve.speed_limit or "-")
    row("Status", ve.status)
    row("Entry Time", ve.entry_time.strftime("%Y-%m-%d %H:%M:%S"))
    row("Exit Time", ve.exit_time.strftime("%Y-%m-%d %H:%M:%S") if ve.exit_time else "-")

    y -= 10 * mm

    # Calculate space for images
    img_height = 60 * mm
    required_space = img_height + 25 * mm

    if y < required_space:  # Not enough space -> New Page
        c.showPage()
        y = height - 30 * mm

    # Evidence Title
    c.setFont("Helvetica-Bold", 12)
    c.drawString(x, y, "Evidence:")
    y -= 8 * mm

    img_w = (width - (2 * x) - 15 * mm) / 2
    img_y = y - img_height  # bottom alignment for images

    # Labels
    c.setFont("Helvetica-Bold", 11)
    c.drawString(x, y, "Entry Image")
    c.drawString(x + img_w + 15 * mm, y, "Exit Image")

    # Draw Entry Image
    if ve.img_entry:
        entry_path = os.path.join(settings.MEDIA_ROOT, ve.img_entry.name)
        if os.path.exists(entry_path):
            c.drawImage(ImageReader(entry_path), x, img_y, width=img_w, height=img_height,
                        preserveAspectRatio=True, anchor='sw')

    # Draw Exit Image
    if ve.img_exit:
        exit_path = os.path.join(settings.MEDIA_ROOT, ve.img_exit.name)
        if os.path.exists(exit_path):
            c.drawImage(ImageReader(exit_path), x + img_w + 15 * mm, img_y,
                        width=img_w, height=img_height,
                        preserveAspectRatio=True, anchor='sw')

    # Footer
    c.setFont("Helvetica", 9)
    c.drawString(x, 10 * mm, f"Report of \n Plate Number : {ve.plate_number}")

    c.save()
    return response
