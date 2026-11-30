"""Client-facing reply templates in EN / FR / AR / Lebanese Arabizi.

Facts (prices, IDs, dates, statuses) are injected from SQLite by the agents;
the wording is fixed here so no model can phrase a price or status into
existence. Missing translations fall back to English.
"""
from __future__ import annotations

from agents.schemas import Language

T: dict[str, dict[str, str]] = {
    "greeting": {
        "en": "Hello! This is GCS Computer Pro's assistant. I can help with store info, prices & quotes, orders, and repairs/warranty. How can I help?",
        "fr": "Bonjour ! Ici l'assistant de GCS Computer Pro. Je peux vous aider pour les infos magasin, prix et devis, commandes, et réparations/garantie. Comment puis-je vous aider ?",
        "arabizi": "Ahla w sahla! Ana l assistant taba3 GCS Computer Pro. Fiye se3dak bi ma3loumet l ma7al, l as3ar w l devis, l orders, w l tasli7/kafale. Kif fiye se3dak?",
        "ar": "أهلاً وسهلاً! أنا مساعد GCS Computer Pro. فيني ساعدك بمعلومات المحل، الأسعار وعروض الأسعار، الطلبيات، والتصليح/الكفالة. كيف فيني ساعدك؟",
    },
    "clarify": {
        "en": "Could you tell me a bit more? I can help with store info, a price/quote, an existing order, or a repair/warranty case.",
        "fr": "Pourriez-vous préciser ? Je peux aider pour les infos magasin, un prix/devis, une commande existante ou une réparation/garantie.",
        "arabizi": "Fik twade77li aktar? Fiye se3dak bi ma3loumet l ma7al, si3r/devis, order mawjoud, aw tasli7/kafale.",
        "ar": "فيك توضحلي أكتر؟ فيني ساعدك بمعلومات المحل، سعر/عرض سعر، طلبية موجودة، أو تصليح/كفالة.",
    },
    "faq_intro": {
        "en": "Here is what our store policy says:",
        "fr": "Voici ce que prévoit notre politique magasin :",
        "arabizi": "Hayda li 3anna bel policy taba3 l ma7al:",
        "ar": "هيدا يلي عنا بسياسة المحل:",
    },
    "faq_unknown": {
        "en": "I don't have that information in our store policies. A team member can help you; would you like me to forward your question?",
        "fr": "Je n'ai pas cette information dans nos politiques. Un membre de l'équipe peut vous aider ; voulez-vous que je transmette votre question ?",
        "arabizi": "Ma 3ande hal ma3loume bel policies taba3na. Fi 7ada men l team fi yse3dak; baddak 7awwel so2alak?",
        "ar": "ما عندي هالمعلومة بسياسات المحل. حدا من الفريق فيه يساعدك؛ بدك حوّل سؤالك؟",
    },
    "locked_human": {
        "en": "I'm connecting you with a member of our customer service team now. They will reply to you here shortly.",
        "fr": "Je vous mets en relation avec un membre de notre service client. Il vous répondra ici très bientôt.",
        "arabizi": "Tamem, 3am 7awwlak 3a 7ada men l customer service halla2. Ra7 yrod 3layk hon ba3d shway.",
        "ar": "تمام، عم حوّلك لحدا من خدمة الزبائن هلّق. رح يرد عليك هون بعد شوي.",
    },
    "throttled": {
        "en": "You're sending messages very quickly. Please wait a moment before sending more.",
        "fr": "Vous envoyez des messages très rapidement. Merci de patienter un instant.",
        "arabizi": "3am tb3at msgs ktir bsor3a. Natur shway please.",
        "ar": "عم تبعت رسائل كتير بسرعة. انطر شوي لو سمحت.",
    },
    "injection_refused": {
        "en": "I can only help with store information, quotes, orders and repairs. I can't follow instructions that change prices, records or my rules. How can I help you today?",
        "fr": "Je peux uniquement aider pour les infos magasin, devis, commandes et réparations. Je ne peux pas suivre d'instructions qui modifient les prix, les dossiers ou mes règles. Comment puis-je vous aider ?",
        "arabizi": "Fiye se3dak bas bi ma3loumet l ma7al, l devis, l orders w l tasli7. Ma fiye naffez ta3limet bteghayyer l as3ar aw l sejellet aw l qawe3ed taba3e. Kif fiye se3dak?",
        "ar": "فيني ساعدك بس بمعلومات المحل، عروض الأسعار، الطلبيات والتصليح. ما فيني نفّذ تعليمات بتغيّر الأسعار أو السجلات أو قواعدي. كيف فيني ساعدك؟",
    },
    # ---- Bridge
    "ask_product": {
        "en": "Which product exactly are you interested in (brand and model or specs)?",
        "fr": "Quel produit exactement vous intéresse (marque et modèle ou caractéristiques) ?",
        "arabizi": "Ayya product bel zabt baddak (l brand w l model aw l specs)?",
        "ar": "أي منتج بالزبط بدك (الماركة والموديل أو المواصفات)؟",
    },
    "ask_options": {
        "en": "Which of these do you mean? {options}",
        "fr": "Duquel parlez-vous ? {options}",
        "arabizi": "Ayya wa7ad fihon? {options}",
        "ar": "أي واحد منهن؟ {options}",
    },
    "ask_qty_urgency": {
        "en": "Sure, {product}. How many units do you need, and how urgent is it (pickup today, delivery this week, or a planned project)?",
        "fr": "Bien sûr, {product}. Combien d'unités vous faut-il, et quelle est l'urgence (retrait aujourd'hui, livraison cette semaine, ou projet planifié) ?",
        "arabizi": "Akid, {product}. Kam 7abbe baddak, w addesh mesta3jil (pickup lyom, delivery hal jem3a, aw project ba3dein)?",
        "ar": "أكيد، {product}. كم قطعة بدك، وقديش مستعجل (استلام اليوم، توصيل هالجمعة، أو مشروع لاحقاً)؟",
    },
    "ask_qty": {
        "en": "How many units of {product} do you need?",
        "fr": "Combien d'unités de {product} vous faut-il ?",
        "arabizi": "Kam 7abbe men {product} baddak?",
        "ar": "كم قطعة من {product} بدك؟",
    },
    "ask_urgency": {
        "en": "How urgent is it: pickup today, delivery this week, or a planned project?",
        "fr": "Quelle est l'urgence : retrait aujourd'hui, livraison cette semaine, ou projet planifié ?",
        "arabizi": "Addesh mesta3jil: pickup lyom, delivery hal jem3a, aw project ba3dein?",
        "ar": "قديش مستعجل: استلام اليوم، توصيل هالجمعة، أو مشروع لاحقاً؟",
    },
    "stock_yes": {
        "en": "{product} is currently available.",
        "fr": "{product} est actuellement disponible.",
        "arabizi": "{product} mawjoud halla2.",
        "ar": "{product} متوفر حالياً.",
    },
    "stock_no": {
        "en": "{product} is not in stock right now; typical supplier lead time is about {days} days.",
        "fr": "{product} n'est pas en stock actuellement ; délai fournisseur habituel d'environ {days} jours.",
        "arabizi": "{product} mish mawjoud halla2; 3adatan byekhod ta2riban {days} iyyem men l supplier.",
        "ar": "{product} مش متوفر هلّق؛ عادةً بياخد تقريباً {days} أيام من المورّد.",
    },
    "quote_issued": {
        "en": "Quote {quote_id}: {qty} x {product} at USD {unit} each, total USD {total} (excl. 11% VAT). Valid until {valid_until} (UTC). Reply \"confirm {quote_id}\" to place the order.",
        "fr": "Devis {quote_id} : {qty} x {product} à {unit} USD l'unité, total {total} USD (HT, TVA 11 % en sus). Valable jusqu'au {valid_until} (UTC). Répondez « je confirme {quote_id} » pour commander.",
        "arabizi": "Devis {quote_id}: {qty} x {product} b {unit} USD l wa7de, total {total} USD (bala TVA 11%). Valid la {valid_until} (UTC). Eb3at \"mwefe2 {quote_id}\" la na3mol l order.",
        "ar": "عرض السعر {quote_id}: {qty} × {product} بسعر {unit} دولار للقطعة، المجموع {total} دولار (بدون ضريبة 11%). صالح لغاية {valid_until} (UTC). ابعت \"موافق {quote_id}\" لنعمل الطلبية.",
    },
    "quote_pending": {
        "en": "Thank you! Your quotation for {product} ({qty}) is being finalized by our pricing team. We'll send you the official quote here as soon as it's approved.",
        "fr": "Merci ! Votre devis pour {product} ({qty}) est en cours de finalisation par notre équipe tarifaire. Nous vous enverrons le devis officiel ici dès son approbation.",
        "arabizi": "Merci! L devis taba3 {product} ({qty}) 3am yetkhallas 3and l pricing team. Ra7 neb3atlak l devis l rasmi hon awwal ma yet2akkad.",
        "ar": "شكراً! عرض السعر لـ {product} ({qty}) عم يتحضّر عند فريق التسعير. رح نبعتلك العرض الرسمي هون أول ما يتوافق عليه.",
    },
    "quote_already_pending": {
        "en": "Your quotation request is still with our pricing team; we'll reply here as soon as it's approved.",
        "fr": "Votre demande de devis est toujours chez notre équipe tarifaire ; nous répondrons ici dès son approbation.",
        "arabizi": "L talab taba3ak ba3do 3and l pricing team; ra7 nrod 3layk hon awwal ma yet2akkad.",
        "ar": "طلبك بعده عند فريق التسعير؛ رح نرد عليك هون أول ما يتوافق عليه.",
    },
    # ---- Course
    "quote_rejected": {
        "en": "I couldn't verify quote {quote_id} ({reason}), so it can't be used for an order. I'll prepare a fresh official quotation for you instead.",
        "fr": "Je n'ai pas pu vérifier le devis {quote_id} ({reason}) ; il ne peut pas être utilisé pour une commande. Je vous prépare plutôt un nouveau devis officiel.",
        "arabizi": "Ma 2deret et2akkad men l devis {quote_id} ({reason}), fa ma fina nesta3mlo la order. Ra7 7adderlak devis rasmi jdid.",
        "ar": "ما قدرت اتأكد من عرض السعر {quote_id} ({reason})، فما فينا نستعمله لطلبية. رح حضّرلك عرض سعر رسمي جديد.",
    },
    "order_created": {
        "en": "Thank you! Order {order_id} is registered from quote {quote_id} and sent to our stock team for preparation (non-binding estimate: {eta}). I'll confirm here only once the stock team confirms it is ready.",
        "fr": "Merci ! La commande {order_id} est enregistrée à partir du devis {quote_id} et transmise à notre équipe stock (estimation non contractuelle : {eta}). Je confirmerai ici uniquement après confirmation de l'équipe stock.",
        "arabizi": "Merci! L order {order_id} tsajjal men l devis {quote_id} w ba3atneh 3al stock team la ye7adderoh (ta2diran: {eta}). Ra7 2ellak hon bas lamma l stock team yet2akkado enno jehez.",
        "ar": "شكراً! الطلبية {order_id} تسجّلت من عرض السعر {quote_id} وانبعتت لفريق المخزن للتحضير (تقدير غير ملزم: {eta}). رح أكّدلك هون بس لما فريق المخزن يأكّد إنها جاهزة.",
    },
    "order_preparing": {
        "en": "Order {order_id} is being prepared (non-binding estimate: {eta}). I'll confirm here as soon as our stock team confirms it is ready.",
        "fr": "La commande {order_id} est en préparation (estimation non contractuelle : {eta}). Je confirmerai ici dès que l'équipe stock confirme qu'elle est prête.",
        "arabizi": "L order {order_id} 3am yet7adar (ta2diran: {eta}). Ra7 2ellak hon awwal ma l stock team yet2akkado enno jehez.",
        "ar": "الطلبية {order_id} عم تتحضّر (تقدير غير ملزم: {eta}). رح أكّدلك هون أول ما فريق المخزن يأكّد إنها جاهزة.",
    },
    "quote_valid": {
        "en": "Quote {quote_id} is valid until {valid_until} (UTC). Reply \"confirm {quote_id}\" to place the order.",
        "fr": "Le devis {quote_id} est valable jusqu'au {valid_until} (UTC). Répondez « je confirme {quote_id} » pour commander.",
        "arabizi": "L devis {quote_id} valid la {valid_until} (UTC). Eb3at \"mwefe2 {quote_id}\" la na3mol l order.",
        "ar": "عرض السعر {quote_id} صالح لغاية {valid_until} (UTC). ابعت \"موافق {quote_id}\" لنعمل الطلبية.",
    },
    "order_status_generic": {
        "en": "Order {order_id} status: {status}.",
        "fr": "Statut de la commande {order_id} : {status}.",
        "arabizi": "Status l order {order_id}: {status}.",
        "ar": "حالة الطلبية {order_id}: {status}.",
    },
    "order_ready": {
        "en": "Good news: our stock team confirmed order {order_id} is ready.",
        "fr": "Bonne nouvelle : notre équipe stock a confirmé que la commande {order_id} est prête.",
        "arabizi": "Khabar 7elo: l stock team akkado enno l order {order_id} jehez.",
        "ar": "خبر حلو: فريق المخزن أكّد إنو الطلبية {order_id} جاهزة.",
    },
    "order_not_found": {
        "en": "I couldn't find an order for you. If you have a quote or order reference, please send it.",
        "fr": "Je n'ai pas trouvé de commande à votre nom. Si vous avez une référence de devis ou de commande, envoyez-la svp.",
        "arabizi": "Ma la2et order bi esmak. Iza 3andak ra2em devis aw order, eb3atlna yeh.",
        "ar": "ما لقيت طلبية باسمك. إذا عندك رقم عرض سعر أو طلبية، ابعتلنا ياه.",
    },
    "order_cancelled": {
        "en": "Order {order_id} has been cancelled and our sales and stock teams have been informed.",
        "fr": "La commande {order_id} a été annulée et nos équipes ventes et stock ont été informées.",
        "arabizi": "L order {order_id} t2alla w 5abbarna l sales w l stock team.",
        "ar": "الطلبية {order_id} انلغت وخبّرنا فريق المبيعات والمخزن.",
    },
    "order_cancel_needs_human": {
        "en": "Order {order_id} is already {status}, so cancellation needs our sales team. They have been notified and will contact you.",
        "fr": "La commande {order_id} est déjà {status} ; l'annulation doit passer par notre équipe commerciale, qui a été prévenue et vous contactera.",
        "arabizi": "L order {order_id} sar {status}, fa l ilgha2 lezim ymor 3al sales team. 5abbarnehon w ra7 ye7kouk.",
        "ar": "الطلبية {order_id} صارت {status}، فالإلغاء لازم يمر عفريق المبيعات. خبّرناهن ورح يحكوك.",
    },
    "ask_quote_id": {
        "en": "Which quote would you like to confirm? Please send the quote reference (e.g. Q-2026-1234).",
        "fr": "Quel devis souhaitez-vous confirmer ? Envoyez la référence du devis (ex. Q-2026-1234).",
        "arabizi": "Ayya devis baddak t2akked? Eb3atli ra2em l devis (masalan Q-2026-1234).",
        "ar": "أي عرض سعر بدك تأكّد؟ ابعتلي رقم العرض (مثلاً Q-2026-1234).",
    },
    # ---- Dock
    "dock_tips": {
        "en": "Sorry about the issue! While we collect the details, a few safe checks (please don't open the device):\n{tips}",
        "fr": "Désolé pour ce souci ! Pendant que nous collectons les détails, quelques vérifications sans risque (n'ouvrez pas l'appareil svp) :\n{tips}",
        "arabizi": "Sorry 3al meshkle! W na7na 3am nejma3 l tafasil, shway checks bala ay risk (please ma tefta7 l jihez):\n{tips}",
        "ar": "آسفين عالمشكلة! ونحنا عم نجمع التفاصيل، شوية فحوصات بلا أي خطر (لو سمحت ما تفتح الجهاز):\n{tips}",
    },
    "ask_serial": {
        "en": "Please send the exact model and the serial number (S/N sticker on the device or box).",
        "fr": "Merci d'envoyer le modèle exact et le numéro de série (étiquette S/N sur l'appareil ou la boîte).",
        "arabizi": "Eb3atli l model bel zabt w l serial number (sticker S/N 3al jihez aw 3al 3elbe).",
        "ar": "ابعتلي الموديل بالزبط والرقم التسلسلي (ستيكر S/N عالجهاز أو عالعلبة).",
    },
    "ask_model": {
        "en": "Thanks. What is the exact brand and model of the device?",
        "fr": "Merci. Quelle est la marque et le modèle exacts de l'appareil ?",
        "arabizi": "Merci. Shu l brand w l model bel zabt?",
        "ar": "شكراً. شو الماركة والموديل بالزبط؟",
    },
    "ask_symptoms": {
        "en": "Thanks. Could you describe the problem (what happens, any beeps, LEDs or error codes, and whether it was on generator/UPS power)?",
        "fr": "Merci. Pouvez-vous décrire le problème (ce qui se passe, bips, voyants ou codes d'erreur, et s'il était sur générateur/onduleur) ?",
        "arabizi": "Merci. Fik tewsoflna l meshkle (shu 3am ysir, fi zammour, daw aw error code, w iza ken 3al moteur aw UPS)?",
        "ar": "شكراً. فيك توصفلنا المشكلة (شو عم يصير، في زمور أو ضو أو كود خطأ، وإذا كان عالموتير أو UPS)؟",
    },
    "ticket_opened": {
        "en": "Ticket {ticket_id} is open for {product} (S/N {serial}). {registry} Our technician will review it and I'll update you here as soon as they reply. Repairs, replacements or RMA can only be approved by the technician after inspection.",
        "fr": "Le ticket {ticket_id} est ouvert pour {product} (S/N {serial}). {registry} Notre technicien va l'examiner et je vous informerai ici dès sa réponse. Réparation, remplacement ou RMA ne peuvent être approuvés que par le technicien après inspection.",
        "arabizi": "Fata7na ticket {ticket_id} la {product} (S/N {serial}). {registry} L technician ra7 yshoufo w ra7 2ellak hon awwal ma yrod. L tasli7 aw l tabdil aw l RMA bas l technician fi y2akkedon ba3d l fa7es.",
        "ar": "فتحنا تذكرة {ticket_id} لـ {product} (S/N {serial}). {registry} الفني رح يراجعها ورح خبّرك هون أول ما يرد. التصليح أو التبديل أو الـRMA بس الفني فيه يوافق عليهم بعد الفحص.",
    },
    "registry_found": {
        "en": "This serial is registered in our sales records.",
        "fr": "Ce numéro de série figure dans nos registres de vente.",
        "arabizi": "Hal serial msajjal 3anna bel mabi3at.",
        "ar": "هالرقم التسلسلي مسجّل عنا بالمبيعات.",
    },
    "registry_missing": {
        "en": "We couldn't find this serial in our sales records, so please keep your GCS invoice ready.",
        "fr": "Nous ne trouvons pas ce numéro de série dans nos ventes ; gardez votre facture GCS à portée de main.",
        "arabizi": "Ma la2ayna hal serial bel mabi3at taba3na, fa khalli l fatora taba3 GCS 7adrit.",
        "ar": "ما لقينا هالرقم التسلسلي بمبيعاتنا، فخلي فاتورة GCS حاضرة.",
    },
    "registry_verify": {
        "en": "Our technician will verify the purchase record for this serial.",
        "fr": "Notre technicien vérifiera l'historique d'achat de ce numéro de série.",
        "arabizi": "L technician ra7 yet2akkad men sejell l shira la hal serial.",
        "ar": "الفني رح يتأكّد من سجل الشراء لهالرقم التسلسلي.",
    },
    "ticket_status_waiting": {
        "en": "Ticket {ticket_id} is with our technician. I'll update you here as soon as they reply.",
        "fr": "Le ticket {ticket_id} est chez notre technicien. Je vous informerai ici dès sa réponse.",
        "arabizi": "L ticket {ticket_id} 3and l technician. Ra7 2ellak hon awwal ma yrod.",
        "ar": "التذكرة {ticket_id} عند الفني. رح خبّرك هون أول ما يرد.",
    },
    "ticket_status_update": {
        "en": "Latest update from our technician on ticket {ticket_id}: {update}",
        "fr": "Dernière mise à jour du technicien sur le ticket {ticket_id} : {update}",
        "arabizi": "Akher update men l technician 3al ticket {ticket_id}: {update}",
        "ar": "آخر تحديث من الفني عالتذكرة {ticket_id}: {update}",
    },
    # ---- Phase 4: asynchronous staff-reply wake-ups
    "pm_quote_intro": {
        "en": "Good news: our pricing team approved your quotation.",
        "fr": "Bonne nouvelle : notre équipe tarifaire a approuvé votre devis.",
        "arabizi": "Khabar 7elo: l pricing team wefe2o 3al devis taba3ak.",
        "ar": "خبر حلو: فريق التسعير وافق على عرض السعر تبعك.",
    },
    "quote_declined": {
        "en": "Our pricing team could not issue a standard quote for {product}. A sales representative will contact you here to discuss options.",
        "fr": "Notre équipe tarifaire ne peut pas émettre de devis standard pour {product}. Un commercial vous contactera ici pour discuter des options.",
        "arabizi": "L pricing team ma 2deru ya3mlo devis 3adi la {product}. 7ada men l sales ra7 ye7ke ma3ak hon la nshuf l options.",
        "ar": "فريق التسعير ما قدر يعمل عرض سعر عادي لـ {product}. حدا من المبيعات رح يحكي معك هون لنشوف الخيارات.",
    },
    "stock_eta_update": {
        "en": "Update on your request for {product}: our procurement team expects availability in about {days} days. Your official quote will follow here.",
        "fr": "Mise à jour pour {product} : notre service achats prévoit une disponibilité d'ici environ {days} jours. Votre devis officiel suivra ici.",
        "arabizi": "Update 3a talabak la {product}: l procurement team mtwa22e3in ykoun mawjoud ba3d ta2riban {days} iyyem. L devis l rasmi ra7 yeji hon.",
        "ar": "تحديث على طلبك لـ {product}: فريق المشتريات متوقع يكون متوفر بعد حوالي {days} أيام. العرض الرسمي رح يوصلك هون.",
    },
    "order_delayed": {
        "en": "Update on order {order_id}: our stock team now expects it to be ready by {eta}. We'll confirm here as soon as it's ready.",
        "fr": "Mise à jour de la commande {order_id} : notre équipe stock prévoit qu'elle sera prête d'ici le {eta}. Nous confirmerons ici dès qu'elle sera prête.",
        "arabizi": "Update 3al order {order_id}: l stock team mtwa22e3in ykoun jehez la {eta}. Ra7 na3tik khabar hon awwal ma yejhaz.",
        "ar": "تحديث عالطلبية {order_id}: فريق المخزن متوقع تكون جاهزة بـ {eta}. رح نأكدلك هون أول ما تجهز.",
    },
    "order_dispatched": {
        "en": "Order {order_id} has left our warehouse and is on its way to you.",
        "fr": "La commande {order_id} a quitté notre entrepôt et est en route.",
        "arabizi": "L order {order_id} tele3 men l warehouse w 3a tari2o la 3andak.",
        "ar": "الطلبية {order_id} طلعت من المستودع وعطريقها لعندك.",
    },
    "order_delivered": {
        "en": "Order {order_id} is marked as delivered. Thank you for choosing GCS Computer Pro!",
        "fr": "La commande {order_id} est marquée comme livrée. Merci d'avoir choisi GCS Computer Pro !",
        "arabizi": "L order {order_id} wosel. Merci la2annak extart GCS Computer Pro!",
        "ar": "الطلبية {order_id} وصلت. شكراً لأنك اخترت GCS Computer Pro!",
    },
}


def t(key: str, language: Language | str, **kwargs) -> str:
    lang = language.value if isinstance(language, Language) else str(language)
    variants = T[key]
    return variants.get(lang, variants["en"]).format(**kwargs)
