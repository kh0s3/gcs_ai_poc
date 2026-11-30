# GCS Computer Pro — Static Warranty, Troubleshooting & RMA Checklists

> **AGENT SCOPE:** `dock` (Primary)
> **STRICT RAG BOUNDARY:** This document provides **intake checklists and static warranty guidelines** only. `Dock` must verify actual model warranty coverage in `products_warranty` (SQLite), check `tickets` (SQLite), email the assigned human technician, and **NEVER** invent repair progress, promise free replacements, or authorize an RMA without an explicit technician email reply.

## 1. Mandatory Intake Checklist (`Dock`)

Before emailing the assigned technician or opening/updating a technical wait state, `Dock` must ensure the following details are collected (prompting politely if Product Model or Serial Number is missing):

1. **Exact Product Brand & Model:** (e.g., *ASUS TUF F15*, *APC Smart-UPS 1500VA*, *Hikvision DS-2CD2047G2*).

2. **Device Serial Number (`S/N`):** Located on the chassis sticker, retail box barcode, or BIOS/device web UI. (Essential for anti-fraud verification that the unit was actually sold by GCS Computer Pro and not a gray-market unit bought elsewhere).

3. **Fault Description & Symptoms:** Exact error behavior, beep pattern, LED status, error code, and whether the issue is constant or intermittent.

4. **Operating Environment Context (Critical in Lebanon):** Whether the device was running on state grid power, neighborhood diesel generator (*moteur*), an AVR/UPS, or a solar inverter when the failure occurred.

## 2. Safe Tier-1 Pre-Checks by Category (Non-Invasive Only)

`Dock` may suggest quick, zero-risk external checks while collecting intake details—**never** instruct a client to open a chassis, break a warranty sticker, short pins, or touch internal high-voltage components:

* **APC UPS & Solar / Power Backup:**

  * Confirm input wall breaker / fused spur is on and test with a known-working load.

  * Distinguish **continuous tone + red Replace Battery LED** (aged/depleted internal battery—often a consumable wear item) vs. **rapid pulsing beep** (overload—disconnect excess devices like laser printers/heaters that must never plug into battery-backed UPS outlets).

* **Hikvision CCTV (DVR / NVR / IP Cameras):**

  * Check whether the PoE switch port link/power LEDs are lit; test with a known-good short factory Cat6 patch cord to isolate field cabling faults from camera hardware faults.

  * *Password Reset Requests:* Require photo of serial sticker + proof of purchase from GCS before technician assists with SADP/XML reset files (anti-unauthorized-access security rule).

* **Laptops, Desktops & Servers:**

  * Verify AC adapter brick LED (if present), test a direct wall/UPS outlet without loose travel adapters, and note any BIOS beep/blink patterns.

* **Printers:**

  * Check paper path for visible torn scraps, confirm genuine vs. third-party refilled toner/ink usage, and record exact LCD error code.

## 3. Standard Warranty Eligibility & Global/Local Exclusions

*(Always cross-check specific SKU duration in `products_warranty` SQLite table; general reference baseline: 12 months for laptops, desktops, monitors, printers and projectors; 24 months for Hikvision cameras/NVRs/DVRs, networking gear and APC UPS electronics; 36 months for servers; solar inverters and panels per the manufacturer certificate. The SQLite record always overrides this baseline):*

### Typically Covered (Manufacturer Manufacturing Defects):

* Spontaneous component failure under normal rated indoor operating conditions within the active warranty period on a GCS-verified serial number.

### Strictly Excluded / Out-of-Warranty Scenarios (Industry & Lebanon Realities):

1. **Unregulated Power & Electrical Burn Damage:** Burnt PCBs, blown MOSFETs/capacitors, melted power jacks, or charred RJ45/HDMI ports caused by generator phase spikes, lightning surges (especially outdoor CCTV/PoE runs without surge arrestors), or reverse-polarity battery hookups.

2. **Physical, Liquid & Environmental Abuse:** Cracked LCD panels, broken hinges, bent CPU socket pins, spilled liquids, heavy dust/grease/insect ingress, or coastal salt-air corrosion on indoor-rated gear mounted outdoors.

3. **Tampering & Unauthorized Repair:** Missing, torn, or heat-lifted serial barcodes or warranty void stickers; third-party repair shop soldering; unauthorized BIOS/firmware flashing (e.g., cross-region Hikvision firmware bricking).

4. **Consumables & Natural Wear:** Printer toners/drums/printheads, cables, and natural battery capacity degradation beyond the specific battery warranty window (6 months).

5. **Non-Genuine Supplies:** Printhead clogs or leaks caused by third-party compatible inks or refilled cartridges.

6. **LCD Pixel Policy:** Minor bright/dark sub-pixel counts below the manufacturer's ISO class threshold (ISO 9241-307 Class II: a panel is replaced only above the manufacturer threshold, typically 3+ bright or 5+ dark sub-pixels; fewer is within specification).

## 4. RMA Drop-off Rules & Diagnostic SLA Reference

* **Data Backup Disclaimer:** Clients must back up all files/recordings before handing in laptops, drives, servers, or NVRs/DVRs. Factory resets or board swaps during RMA may wipe all user data permanently.

* **Accessories Required on Drop-off:** Bring the faulty unit plus original AC charger/power brick (for laptops/mini-devices) and GCS invoice reference (plus any detachable battery, the NVR/DVR hard drives only when the fault involves recording, the original box for DOA swaps, and the ticket reference if one was already opened).

* **Typical Diagnostic Bench Assessment Window (Static Reference Only):** Usually 3–5 business days after physical drop-off at the service center (distributor/international RMA escalations take 2–4 weeks).

* **Uncollected Repair Policy:** Repaired or inspected equipment left uncollected for more than 60 days after notification incurs storage fees or disposal per store terms.

## 5. Mandatory Technician Gate (`Dock` Hard Rule)

1. Query `products_warranty` and `tickets` in SQLite.

2. Send an internal email to the assigned technician (`config/staff_directory.json`) containing masked client hash, model, serial number, warranty table lookup result, and concise symptom summary.

3. Insert `WAITING_INTERNAL` into `pending_actions`.

4. **Wait:** Only communicate repair outcomes, RMA approvals, out-of-warranty repair quotes, or pickup readiness **after** the human technician replies on that email thread.