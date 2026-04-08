# monitoring/ai_utils.py

import os
import cv2
import numpy as np

from django.conf import settings

try:
    from ultralytics import YOLO
except ImportError:
    YOLO = None

try:
    import easyocr
except ImportError:
    easyocr = None

# ------------------------------------------------------------------
# Model paths (adjust if you keep models elsewhere)
# ------------------------------------------------------------------
VEHICLE_MODEL_PATH = os.path.join(settings.BASE_DIR, "models", "yolov8_vehicle.pt")
PLATE_MODEL_PATH   = os.path.join(settings.BASE_DIR, "models", "yolov8_plate.pt")

_vehicle_model = None
_plate_model = None
_ocr_reader = None

# ------------------------------------------------------------------
# Speed limits by vehicle type
# ------------------------------------------------------------------
VEHICLE_SPEED_LIMITS = {
    "Car":     80.0,
    "Bike":    60.0,
    "Truck":   50.0,
    "Bus":     50.0,
}

# ------------------------------------------------------------------
# Lazy model loaders
# ------------------------------------------------------------------
def _load_vehicle_model():
    global _vehicle_model
    if _vehicle_model is None and YOLO is not None and os.path.exists(VEHICLE_MODEL_PATH):
        _vehicle_model = YOLO(VEHICLE_MODEL_PATH)
    return _vehicle_model

def _load_plate_model():
    global _plate_model
    if _plate_model is None and YOLO is not None and os.path.exists(PLATE_MODEL_PATH):
        _plate_model = YOLO(PLATE_MODEL_PATH)
    return _plate_model

def _load_ocr():
    global _ocr_reader
    if _ocr_reader is None and easyocr is not None:
        # English is enough for Indian-style plates (A–Z, 0–9)
        _ocr_reader = easyocr.Reader(['en'], gpu=False)
    return _ocr_reader

# ------------------------------------------------------------------
# Hybrid upscale for OCR: simple upscale, with optional AI SR if added
# ------------------------------------------------------------------
def _upscale_hybrid(img_bgr):
    """
    Hybrid super-resolution:
    1) Always do a simple 2x bicubic upscale (fast, works everywhere).
    2) If OpenCV dnn_superres + model are available, apply that on top.

    If you later add an ESRGAN / ESPCN model, you can plug it here.
    """
    # Basic 2x upscale
    up = cv2.resize(img_bgr, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)

    # Try AI SR if OpenCV-contrib and model are available (optional)
    try:
        from cv2.dnn_superres import DnnSuperResImpl_create
        sr = DnnSuperResImpl_create()

        # Example model path (you can download ESPCN_x2.pb and place under models/)
        sr_model_path = os.path.join(settings.BASE_DIR, "models", "ESPCN_x2.pb")
        if os.path.exists(sr_model_path):
            sr.readModel(sr_model_path)
            sr.setModel("espcn", 2)
            up = sr.upsample(up)
    except Exception:
        # If anything fails, we keep simple upscaled version
        pass

    return up

# ------------------------------------------------------------------
# Image preprocessing for OCR
# ------------------------------------------------------------------
def _preprocess_for_ocr(plate_bgr):
    """
    Generate several processed versions of the plate crop for OCR.
    We'll run OCR on each and pick the best result.
    """
    variants = []

    # 1) Original resized + hybrid upscale
    base = _upscale_hybrid(plate_bgr)
    variants.append(base)

    # Convert to gray
    gray = cv2.cvtColor(base, cv2.COLOR_BGR2GRAY)

    # 2) CLAHE (helps with mobile screen glare / uneven light)
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    gray_clahe = clahe.apply(gray)
    variants.append(cv2.cvtColor(gray_clahe, cv2.COLOR_GRAY2BGR))

    # 3) Adaptive threshold (b/w)
    th = cv2.adaptiveThreshold(
        gray_clahe, 255,
        cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
        cv2.THRESH_BINARY, 11, 2
    )
    variants.append(cv2.cvtColor(th, cv2.COLOR_GRAY2BGR))

    # 4) Slight blur then threshold (helps reduce noise)
    blur = cv2.GaussianBlur(gray_clahe, (3, 3), 0)
    _, th2 = cv2.threshold(blur, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    variants.append(cv2.cvtColor(th2, cv2.COLOR_GRAY2BGR))

    return variants

# ------------------------------------------------------------------
# Clean OCR text: keep only A–Z, 0–9, remove spaces, normalize
# ------------------------------------------------------------------
def _clean_plate_text(text):
    if not text:
        return ""
    text = text.upper()
    cleaned = "".join(ch for ch in text if ch.isalnum())
    # Indian plates are usually between 6 and 10 chars (rough idea)
    if len(cleaned) < 5:
        return ""
    return cleaned

# ------------------------------------------------------------------
# Run OCR on multiple variants and pick best
# ------------------------------------------------------------------
def _ocr_on_variants(plate_bgr):
    reader = _load_ocr()
    if reader is None:
        return "", 0.0

    best_text = ""
    best_conf = 0.0

    variants = _preprocess_for_ocr(plate_bgr)

    for v in variants:
        # easyocr expects RGB
        rgb = cv2.cvtColor(v, cv2.COLOR_BGR2RGB)
        try:
            results = reader.readtext(rgb, detail=1)
        except Exception:
            continue

        for (_, text, conf) in results:
            cleaned = _clean_plate_text(text)
            if not cleaned:
                continue
            # prefer higher confidence & reasonable length
            if conf > best_conf and 5 <= len(cleaned) <= 12:
                best_conf = float(conf)
                best_text = cleaned

    return best_text, best_conf

# ------------------------------------------------------------------
# Fallback plate detection using contours (if YOLO fails)
# ------------------------------------------------------------------
def _fallback_plate_by_contours(frame_bgr):
    """
    Very rough plate finder using edges and contours.
    Returns list of candidate crops.
    """
    gray = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY)
    gray = cv2.bilateralFilter(gray, 11, 17, 17)
    edged = cv2.Canny(gray, 50, 200)

    contours, _ = cv2.findContours(edged.copy(), cv2.RETR_TREE, cv2.CHAIN_APPROX_SIMPLE)
    contours = sorted(contours, key=cv2.contourArea, reverse=True)[:10]

    h, w = frame_bgr.shape[:2]
    candidates = []

    for cnt in contours:
        peri = cv2.arcLength(cnt, True)
        approx = cv2.approxPolyDP(cnt, 0.02 * peri, True)

        # Plate is usually a quadrilateral
        if len(approx) not in (4, 5):
            continue

        x, y, cw, ch = cv2.boundingRect(approx)

        # Basic ratio + size checks (rough)
        aspect = cw / float(ch) if ch > 0 else 0
        if aspect < 2.0 or aspect > 6.5:
            continue
        if cw < 60 or ch < 15:
            continue
        if x < 0 or y < 0 or x + cw > w or y + ch > h:
            continue

        crop = frame_bgr[y:y + ch, x:x + cw].copy()
        candidates.append(crop)

    return candidates

# ------------------------------------------------------------------
# Public: detect vehicle type using YOLO model
# ------------------------------------------------------------------
def detect_vehicle_type(frame_bgr, conf_thresh=0.4):
    """
    Detect vehicle type (Car/Bike/Truck/Bus).
    Returns None if no vehicle confidently detected.
    """
    model = _load_vehicle_model()
    if model is None:
        return None

    try:
        results = model(frame_bgr, verbose=False)
    except Exception:
        return None

    best_label = None
    best_conf = 0.0

    if not results:
        return None

    for r in results:
        if not hasattr(r, "boxes") or r.boxes is None:
            continue
        for box in r.boxes:
            c = float(box.conf[0])
            if c < conf_thresh:
                continue
            cls_idx = int(box.cls[0])
            raw_name = str(model.names.get(cls_idx, "")).lower()

            mapped = None
            if "car" in raw_name:
                mapped = "Car"
            elif "bike" in raw_name or "motorcycle" in raw_name:
                mapped = "Bike"
            elif "truck" in raw_name or "lorry" in raw_name:
                mapped = "Truck"
            elif "bus" in raw_name:
                mapped = "Bus"

            if mapped and c > best_conf:
                best_conf = c
                best_label = mapped

    return best_label

# ------------------------------------------------------------------
# Public: detect plate + OCR with YOLO + fallback + improved pipeline
# ------------------------------------------------------------------
def detect_plate_and_ocr(frame_bgr, plate_conf_thresh=0.35):
    """
    Full ANPR pipeline:
    1) Try YOLO plate detection.
    2) If nothing found, fallback to contour-based heuristic.
    3) For each candidate crop, run robust OCR on multiple variants.
    4) Return best plate text and crop.
    """
    model = _load_plate_model()
    h, w = frame_bgr.shape[:2]

    candidates = []

    # 1) YOLO-based plate detection
    if model is not None:
        try:
            results = model(frame_bgr, verbose=False)
        except Exception:
            results = []

        for r in results:
            if not hasattr(r, "boxes") or r.boxes is None:
                continue
            for box in r.boxes:
                c = float(box.conf[0])
                if c < plate_conf_thresh:
                    continue
                x1, y1, x2, y2 = box.xyxy[0].tolist()
                x1 = max(int(x1), 0)
                y1 = max(int(y1), 0)
                x2 = min(int(x2), w)
                y2 = min(int(y2), h)
                if x2 <= x1 or y2 <= y1:
                    continue
                crop = frame_bgr[y1:y2, x1:x2].copy()
                candidates.append(crop)

    # 2) Fallback: contour-based if YOLO gave nothing
    if not candidates:
        contour_crops = _fallback_plate_by_contours(frame_bgr)
        candidates.extend(contour_crops)

    # If still no candidates, return nothing
    if not candidates:
        return "", None

    # 3) Run OCR on each candidate and pick best
    best_text = ""
    best_conf = 0.0
    best_crop = None

    for crop in candidates:
        text, conf = _ocr_on_variants(crop)
        if not text:
            continue

        # Basic heuristic: prefer longer plausible plates with higher conf
        score = conf + 0.5 * min(len(text), 10)

        if score > best_conf:
            best_conf = score
            best_text = text
            best_crop = crop

    # 4) Final clean-up
    best_text = _clean_plate_text(best_text)

    if not best_text:
        return "", None

    return best_text, best_crop