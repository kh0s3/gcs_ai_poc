# GCS Computer Pro — Multilingual, Lebanese Arabizi & Escalation Reference

> **AGENT SCOPE:** `atlas` (Primary Normalizer & Sentiment Guardrail), `bridge`, `course`, `dock`
> **PURPOSE:** Static linguistic mapping for trilingual code-switching (Lebanese Arabizi + Arabic script + French + English) into clean English hardware search tokens, plus global/local abuse & slur recognition for mandatory human escalation.

---

## 1. Lebanese Arabizi Character & Phonetic Key

Clients frequently mix numbers, Latin letters, French terms, and English model codes in the same sentence, often with inconsistent spelling:

- `2` = ء / أ / ق (glottal stop, or *qaf* in Lebanese dialect: e.g., `2adde` = how much, `2ata3` = cut out/disconnected)
- `3` = ع (*ayn*: e.g., `3ajil` = urgent, `3atlan` = broken, `ma3` = with)
- `3'` or `gh` or `8` = غ (*ghayn*: e.g., `8ale` / `ghale` = expensive, `shaghale` = working)
- `5` or `kh` = خ (*kha*: e.g., `5arben` / `kharben` = broken/defective, `5assem` = discount)
- `6` or `t` = ط (*ta*: e.g., `6ab3a` = printer, `ba6ariya` = battery)
- `7` = ح (*ha*: e.g., `7ada` = someone, `7aki` = talk, `7arara` = overheating)
- `9` = ص / ق (*sad* or *qaf*: e.g., `9eyene` = maintenance/repair)

## 2. Commercial, Quoting & Urgency Intents (Trilingual Mapping)

| Client Phrase (Arabizi / AR / FR)                                                         | Normalized English Intent           | Target Agent Hint                         |
| :---------------------------------------------------------------------------------------- | :---------------------------------- | :---------------------------------------- |
| `baddi` / `badna` / `je veux` / `محتاج`                                      | "I want / We need"                  | Intent prefix                             |
| `2adde` / `addech` / `b kam` / `combien` / `prix` / `سعر`                  | Price inquiry                       | `Bridge` (never `Atlas`)              |
| `as3ar` / `devis` / `offre de prix` / `عرض سعر`                             | Official quotation request          | `Bridge`                                |
| `fi menno?` / `mawjoud?` / `dispo?` / `en stock?` / `متوفر`                | Live stock check                    | `Bridge`                                |
| `kamm 7abbe` / `quantité` / `كم قطعة`                                        | Quantity (`quantity`)             | `Bridge` slot                           |
| `3ajil` / `sari3` / `ضروري` / `urgent` / `halla2` (now) / `lyom` (today) | High urgency (`urgency = urgent`) | `Bridge` / `Course`                   |
| `mish مستعجل` / `3a mahlak` / `pas pressé`                                   | Normal/low urgency                  | `Bridge` slot                           |
| `5assem` / `discount` / `remise` / `prix revendeur` / `سعر جملة`         | Wholesale / B2B discount request    | `Bridge` (route to `pricing_manager`) |
| `mwefe2` / `ok 3al devis` / `je confirme la commande` / `اعتمد الطلب`   | Quote accepted -> Convert to order  | `Course`                                |
| `ayne sar l order?` / `où est ma commande?` / `وين طلبيتي`                | Order status / ETA check            | `Course`                                |
| `jehez lal pickup?` / `prêt à récupérer?`                                         | Ready for pickup inquiry            | `Course`                                |
| `fatora` / `facture` / `TVA` / `فاتورة ضريبية`                        | Invoice / VAT receipt               | `Atlas` (policy) or `Course` (order)  |
| `wayn far3kon?` / `adresse` / `ayya se3a btefta7o?` / `horaires`                  | Branch address / opening hours      | `Atlas` (Static RAG)                    |

## 3. Hardware & Technical Troubleshooting Vocabulary

| Local / French / Arabic Term                                                          | Normalized English Hardware / Fault Token    |
| :------------------------------------------------------------------------------------ | :------------------------------------------- |
| `kahraba` / `ups` / `ondulateur` / `انفرتر` / `taqa shamsiyye`        | Power backup / UPS / Solar inverter          |
| `ba6ariya` / `batterie` / `بطارية منفوخة`                           | Battery / Swollen UPS or laptop battery      |
| `kamera` / `caméra surveillance` / `كاميرات مراقبة`               | CCTV Security Camera (e.g., Hikvision)       |
| `tesjil` / `enregistreur` / `جهاز تسجيل`                               | DVR / NVR video recorder                     |
| `switch poe` / `routeur` / `ta2weyet wifi` / `point d'accès`                 | PoE Switch / Router / Wi-Fi Access Point     |
| `kabl` / `câble réseau` / `boble cat6` / `لفة كابل`                  | Ethernet cable / 305m Cat6 roll / patch cord |
| `6ab3a` / `imprimante` / `7eber` / `cartouche` / `toner`                    | Printer / Ink / Toner cartridge              |
| `shashe` / `écran` / `maksoura` / `cassé`                                   | Monitor / Laptop screen / Cracked display    |
| `3atlan` / `kharben` / `ma bi dawi` / `ne s'allume plus` / `طافي`       | Defective / Dead / Will not power on         |
| `bi 6affi لحالو` / `bye7ma` / `surchauffe` / `بيعمل ريستارت` | Auto-shutdown / Overheating / Boot loop      |
| `bi zammer` / `bip continu` / `ضو أحمر`                                   | Continuous UPS alarm beep / Red fault LED    |
| `kafale` / `garantie` / `9eyene` / `تصليح` / `RMA`                     | Warranty check / Repair ticket (`Dock`)    |

## 4. Explicit Human Handoff Phrases (`ai_locked = True`)

Immediately lock AI and escalate to Customer Service Lead if the client says any equivalent of:

- **Arabizi:** `baddi ehke ma3 7ada`, `7awelne 3a moudir`, `ma baddi robot`, `ma baddi AI`, `khalli 7ada yde22ele`
- **Arabic:** `بدي احكي مع حدا`, `حولني لموظف`, `بدي المدير`, `ما بدي رد آلي`
- **French:** `je veux parler à un humain`, `passez-moi un responsable`, `arrêtez le bot`
- **English:** `speak to a human`, `real person`, `get me a manager`, `transfer to agent`

## 5. Profanity, Vulgarity, Threats & Slur Detection Rules (Global + Regional)

Sentiment analysis must treat **severe hostility, personal insults, sexual vulgarity, threats, or discriminatory slurs** in ANY language as a critical escalation trigger (`ai_locked = True` -> CS Lead), while distinguishing benign frustration about hardware from abusive conduct:

- **Category A — Lebanese & Pan-Arabic Vulgarity / Insults (Immediate Escalation):**
  - Sexual/familial profanity roots in Arabizi or Arabic script (e.g., `kess*`, `ayr*`, `sharmout*`, `manyouk*`, `3ars*`, `khara`, `kol khara`, `yel3an*`, `tfou`, `wlad l *`, `ibn l *`, `zbele`, `nassabin`, `er`, `w ess`, `w zaber` [scammers/thieves accusation], `7aramiyye`).
- **Category B — French, English & International Profanity / Slurs (Immediate Escalation):**
  - French abuse: `connard`, `putain` (when directed abusively at staff), `enculé`, `merde de service`, `voleurs`, `escrocs`, `ferme ta gueule`, `nique*`.
  - English/Global abuse: `f*ck`, `b*tch`, `scammers`, `frauds`, `piece of sh*t`, racial/ethnic/religious/sectarian slurs from any region, or Español/global equivalents (`puta`, `mierda`, `estafadores`) encountered in multicultural B2B chats.
- **Category C — Legal, Physical, or Reputational Threats (Immediate Escalation):**
  - Threats to visit the showroom aggressively, harm staff, file police/ministry complaints (*7emeyet l mostahlek* / Consumer Protection lawsuits), or post viral defamatory attacks.
- **False-Positive Caution (Do NOT misclassify technical terms as slurs):**
  - Hardware terms like *"master/slave inverter configuration"*, *"female/male BNC connector"*, *"dead server"*, *"kill process"*, *"blacklisted serial"*, or mild non-abusive expressions like *"ya zalame l UPS kharben"* ("man, the UPS is broken") are normal support speech and must **NOT** lock the session unless accompanied by abuse or an explicit human request.
