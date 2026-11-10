import os
import shutil
from PIL import Image

static_img_dir = r"C:\360prt\traveling_booking_platform\code\travel_booking\travel_user\static\image"
backup_dir = os.path.join(static_img_dir, "backup")
os.makedirs(backup_dir, exist_ok=True)

# 1. Backup original images if not already backed up
for fname in ["Green TripWay Travel Logo.png", "tripway-logo.png", "tripway-logo-light.png"]:
    src_file = os.path.join(static_img_dir, fname)
    bak_file = os.path.join(backup_dir, fname)
    if os.path.exists(src_file) and not os.path.exists(bak_file):
        shutil.copy2(src_file, bak_file)
        print(f"Backed up {fname}")

# 2. Source user image
user_uploaded_path = r"C:\Users\simha\.gemini\antigravity\brain\4c9574a3-2951-4a20-a254-48252f59c4f3\.user_uploaded\media_1793853929451_d4f12d7e.png"
raw_img = Image.open(user_uploaded_path).convert("RGBA")

# Copy the original raw uploaded image as reference
raw_img.save(os.path.join(static_img_dir, "tripway-user-logo-raw.png"))

# 3. Crop content (bbox 0, 8, 220, 66)
crop_box = (0, 8, 220, 66)
base_crop = raw_img.crop(crop_box)

# 4. Generate transparent dark-text version (standard logo)
bg_r, bg_g, bg_b = 237, 247, 239
w, h = base_crop.size

logo_trans = Image.new("RGBA", (w, h))
for y in range(h):
    for x in range(w):
        r, g, b, a = base_crop.getpixel((x, y))
        dist = ((r - bg_r)**2 + (g - bg_g)**2 + (b - bg_b)**2)**0.5
        if dist < 12:
            logo_trans.putpixel((x, y), (0, 0, 0, 0))
        elif dist < 30:
            alpha = int(255 * (dist - 12) / 18)
            logo_trans.putpixel((x, y), (r, g, b, alpha))
        else:
            logo_trans.putpixel((x, y), (r, g, b, 255))

# 5. Generate light-mode version (for dark backgrounds like footer)
# Text "Tripway" -> white (255, 255, 255)
# Subtitle "PARTNER PORTAL" -> light mint (177, 240, 206)
# Icon (x <= 60): keep original dark green box with mint trees, or enhance slightly
logo_light = Image.new("RGBA", (w, h))
for y in range(h):
    for x in range(w):
        r, g, b, a = logo_trans.getpixel((x, y))
        if a == 0:
            logo_light.putpixel((x, y), (0, 0, 0, 0))
        elif x > 65: # text area
            if y < 37: # "Tripway" text
                # Map to white with preserved alpha
                logo_light.putpixel((x, y), (255, 255, 255, a))
            else: # "PARTNER PORTAL"
                logo_light.putpixel((x, y), (177, 240, 206, a))
        else:
            # Icon badge: keep
            logo_light.putpixel((x, y), (r, g, b, a))

# 6. High-res scaling (2x and 3x) with Lanczos for retina displays and standard template dimensions
scale = 3
w_scaled, h_scaled = w * scale, h * scale

logo_trans_hires = logo_trans.resize((w_scaled, h_scaled), Image.Resampling.LANCZOS)
logo_light_hires = logo_light.resize((w_scaled, h_scaled), Image.Resampling.LANCZOS)
base_crop_hires = base_crop.resize((w_scaled, h_scaled), Image.Resampling.LANCZOS)

# 7. Save to target files
# Target 1: tripway-logo.png
target_logo = os.path.join(static_img_dir, "tripway-logo.png")
logo_trans_hires.save(target_logo)
print(f"Saved {target_logo} ({logo_trans_hires.size})")

# Target 2: tripway-logo-light.png
target_light = os.path.join(static_img_dir, "tripway-logo-light.png")
logo_light_hires.save(target_light)
print(f"Saved {target_light} ({logo_light_hires.size})")

# Target 3: Green TripWay Travel Logo.png
target_green = os.path.join(static_img_dir, "Green TripWay Travel Logo.png")
logo_trans_hires.save(target_green)
print(f"Saved {target_green} ({logo_trans_hires.size})")

print("All logos processed and saved successfully!")
