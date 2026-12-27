# -*- coding: utf-8 -*-
"""Bilingual (FR/AR) user manual served lazily from GET /manual/chapter/{chapter_id}.

Single source of truth for both the Admin manual panel and assistant RAG search
(`app.modules.assistant.rag` imports `SPECIFIC_CHAPTER_DATA`).
Every chapter reflects real routes, workflows, and keyboard shortcuts.
"""
from __future__ import annotations

import html
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse

from app.web.deps import get_current_user

MANUAL_CHAPTERS: dict[str, str] = {}

router = APIRouter()

SPECIFIC_CHAPTER_DATA: dict[str, dict[str, Any]] = {
    "1-1": {
        "fr_title": "Connexion, session et mot de passe",
        "ar_title": "الدخول والجلسة وكلمة المرور",
        "fr_summary": "L'accès à FABOuanes est protégé par compte utilisateur et code PIN (ou mot de passe) avec déconnexion automatique après 15 minutes d'inactivité.",
        "ar_summary": "الدخول إلى فاب وناس محمي بحساب مستخدم ورمز PIN (أو كلمة مرور)، وتُغلق الجلسة تلقائيًا بعد 15 دقيقة من عدم الاستخدام.",
        "fr_usage": [
            "Saisissez votre identifiant et votre code PIN (4 chiffres par défaut) sur la page de connexion.",
            "En cas de première connexion avec un mot de passe par défaut, changez-le immédiatement sur l'écran demandé.",
            "Pour modifier un mot de passe plus tard : Paramètres & supervision → Utilisateurs (les administrateurs vérifient aussi les mises à jour GitHub via le menu utilisateur → Mises à jour).",
            "Cliquez sur Déconnexion avant de quitter le poste ; la session est aussi révoquée automatiquement après un changement de mot de passe.",
        ],
        "ar_usage": [
            "أدخل اسم المستخدم ورمز PIN (4 أرقام افتراضيًا) في صفحة الدخول.",
            "عند أول دخول بكلمة مرور افتراضية، غيّرها فورًا في الشاشة التي تظهر لك.",
            "لتغيير كلمة المرور لاحقًا: الإعدادات والإشراف ← المستخدمون (كما يمكن للمدير التحقق من تحديثات GitHub عبر قائمة المستخدم ← التحديثات).",
            "اضغط تسجيل الخروج قبل مغادرة الجهاز، كما تُلغى الجلسات السابقة تلقائيًا بعد تغيير كلمة المرور.",
        ],
        "fr_example": "Si vous saisissez un mauvais code plusieurs fois, le compte est temporairement verrouillé (erreur HTTP 423/429) pour bloquer les essais abusifs.",
        "ar_example": "عند إدخال رمز خاطئ عدة مرات، يُقفل الحساب مؤقتًا (HTTP 423/429) لمنع المحاولات غير المصرح بها.",
    },
    "1-2": {
        "fr_title": "Accès mobile et mode hors-ligne",
        "ar_title": "الوصول من الهاتف والعمل دون إنترنت",
        "fr_summary": "Le téléphone accède à la même interface web via le réseau local (sans application à installer). La pastille réseau en haut suit l'état de connexion et les opérations en attente.",
        "ar_summary": "يمكن للهاتف فتح نفس الواجهة عبر الشبكة المحلية دون تثبيت تطبيق منفصل. تعرض شارة الشبكة العلوية حالة الاتصال والعمليات المنتظرة.",
        "fr_usage": [
            "Ouvrez Outils → Connexion mobile (/mobile-connect) sur le poste principal.",
            "Scannez le QR code affiché avec l'appareil photo du téléphone (connecté au même réseau Wi-Fi local).",
            "En cas de coupure réseau, la pastille en haut passe en Hors-ligne et affiche le nombre d'opérations locales en attente ou en conflit.",
            "Au retour du réseau, cliquez sur la pastille pour lancer la synchronisation et vérifiez immédiatement s'il reste un conflit (badge rouge).",
        ],
        "ar_usage": [
            "افتح الأدوات ← اتصال الهاتف (/mobile-connect) على الحاسوب الرئيسي.",
            "امسح رمز QR بكاميرا الهاتف المتصل بنفس شبكة Wi-Fi المحلية.",
            "عند انقطاع الشبكة، تتحول الشارة العلوية إلى «دون اتصال» وتعرض عدد العمليات المعلقة أو المتعارضة.",
            "عند عودة الشبكة، اضغط على الشارة للمزامنة وتحقق فورًا من عدم بقاء أي تعارض (شارة حمراء).",
        ],
        "fr_example": "Un conflit hors-ligne (ex. stock insuffisant ou doublon) n'est jamais marqué comme réussi : corrigez ou relancez l'opération depuis la file d'attente.",
        "ar_example": "التعارض أثناء المزامنة (مثل نقص المخزون أو التكرار) لا يُسجَّل أبدًا كعملية ناجحة حتى تتم مراجعته وتصحيحه.",
    },
    "1-3": {
        "fr_title": "Interface, thème, sons et fenêtre bureau",
        "ar_title": "الواجهة والمظهر والصوت ونافذة سطح المكتب",
        "fr_summary": "Personnalisez votre confort visuel depuis la barre supérieure. Les préférences d'affichage sont sauvegardées sur le navigateur.",
        "ar_summary": "خصّص راحة العرض من الشريط العلوي، وتُحفظ تفضيلات الواجهة في المتصفح.",
        "fr_usage": [
            "Icône Soleil/Lune : bascule instantanément entre mode clair et mode sombre.",
            "Icône Haut-parleur : active ou coupe les effets sonores de clic, succès et erreur.",
            "Bouton Rechercher (ou Ctrl+K) : ouvre la recherche rapide dans toute l'application.",
            "Application bureau Windows : double-cliquez sur une zone vide de la barre supérieure pour maximiser ou restaurer la fenêtre tout en gardant la barre des tâches visible.",
        ],
        "ar_usage": [
            "أيقونة الشمس/الهلال: التبديل الفوري بين المظهر الفاتح والداكن.",
            "أيقونة الصوت: تفعيل أو كتم المؤثرات الصوتية للنقر والنجاح والأخطاء.",
            "زر البحث (أو Ctrl+K): فتح البحث السريع في كامل التطبيق.",
            "نسخة سطح المكتب Windows: انقر نقرًا مزدوجًا على منطقة فارغة في الشريط العلوي للتكبير أو الاستعادة مع إبقاء شريط المهام ظاهرًا.",
        ],
        "fr_example": "Pour déplacer la fenêtre sans bordures sur Windows, maintenez le bouton gauche sur une zone vide de la barre supérieure et glissez (seuil 4 px).",
        "ar_example": "لتحريك النافذة على Windows، اضغط باستمرار على منطقة فارغة في الشريط العلوي واسحب.",
    },
    "2-1": {
        "fr_title": "Tableau de bord : KPIs et graphiques",
        "ar_title": "لوحة القيادة: المؤشرات والرسوم البيانية",
        "fr_summary": "Le tableau de bord (/dashboard) regroupe les ventes, encaissements, bénéfices et créances clients en direct, calculés depuis les écritures PostgreSQL.",
        "ar_summary": "تجمع لوحة القيادة (/dashboard) المبيعات والتحصيلات والأرباح والديون مباشرة من قاعدة البيانات PostgreSQL.",
        "fr_usage": [
            "Utilisez les boutons de période (Jour, Semaine, Mois, etc.) pour comparer l'activité.",
            "Consultez les courbes et les cartes KPI pour suivre l'évolution des ventes, de la caisse, du bénéfice et des créances.",
            "Pour contrôler la clôture d'une journée précise, utilisez la consultation à date (/api/kpi-at-date).",
            "Utilisez le bouton + Ajouter (ou /operations/new) pour enregistrer directement une nouvelle opération.",
        ],
        "ar_usage": [
            "استخدم أزرار الفترة (يوم، أسبوع، شهر...) لمقارنة النشاط.",
            "راجع المنحنيات وبطاقات المؤشرات لمتابعة المبيعات والصندوق والأرباح والديون.",
            "للتحقق من رصيد يوم محدد، راجع المؤشرات حسب التاريخ (/api/kpi-at-date).",
            "استخدم زر + إضافة للانتقال مباشرة إلى تسجيل عملية جديدة.",
        ],
        "fr_example": "Une vente enregistrée à crédit augmente immédiatement les créances clients et les ventes du jour sans attendre de recalcul manuel.",
        "ar_example": "تسجيل عملية بيع بالآجل يرفع فورًا من مبيعات اليوم والديون المستحقة دون الحاجة لتحديث يدوي.",
    },
    "2-2": {
        "fr_title": "Assistant IA : analyse et actions confirmées",
        "ar_title": "المساعد الذكي: التحليل والعمليات المؤكدة",
        "fr_summary": "L'Assistant IA répond aux questions en langage naturel sur vos données en lecture seule (SELECT), lit vos pièces jointes et exige toujours votre confirmation explicite avant toute écriture.",
        "ar_summary": "يجيب المساعد الذكي عن أسئلتك حول البيانات (قراءة فقط SELECT)، ويستقبل المرفقات، ويطلب دائمًا تأكيدًا صريحًا قبل أي عملية تعديل أو تسجيل.",
        "fr_usage": [
            "Appuyez sur Ctrl+J (ou / hors champ texte) pour placer le curseur dans la barre de l'Assistant IA.",
            "Posez une question claire ou cliquez sur une puce rapide (ex. bilan du jour) ; vous pouvez aussi joindre un fichier Excel, PDF ou image.",
            "Si le navigateur et HTTPS/localhost le permettent, le bouton micro enregistre un message vocal ; en cas d'erreur de lecture audio, rien n'est envoyé.",
            "Toute action d'écriture (vente, paiement, création) affiche un encadré Validation d'action requise : vérifiez le détail puis cliquez sur Confirmer ou Annuler.",
        ],
        "ar_usage": [
            "اضغط Ctrl+J (أو / خارج حقول الكتابة) للتركيز على شريط المساعد الذكي.",
            "اطرح سؤالك أو اختر أحد الاختصارات السريعة (مثل ملخص اليوم)، ويمكنك إرفاق ملف Excel أو PDF أو صورة.",
            "عند توفر دعم الميكروفون (HTTPS أو localhost)، يرسل زر الميكروفون رسالة صوتية؛ وفي حال تعذّر قراءة الصوت لا يُرسل أي طلب.",
            "أي عملية كتابة (بيع، دفع، إنشاء) تعرض بطاقة تأكيد: راجع التفاصيل ثم اضغط تأكيد أو إلغاء.",
        ],
        "fr_example": "La configuration du modèle (Gemini ou Ollama local) et de la clé API se gère dans Paramètres & supervision → Assistant IA (/admin).",
        "ar_example": "يتم ضبط النموذج (Gemini أو Ollama المحلي) ومفتاح API من الإعدادات والمراقبة ← المساعد الذكي (/admin).",
    },
    "3-1": {
        "fr_title": "Clients et fournisseurs",
        "ar_title": "العملاء والموردون",
        "fr_summary": "La section Contacts (/contacts) centralise les fiches clients et fournisseurs, leurs soldes, plafonds de crédit et historiques complets.",
        "ar_summary": "تجمع صفحة جهات الاتصال (/contacts) بطاقات العملاء والموردين والأرصدة وسقف الائتمان وسجل الحركات.",
        "fr_usage": [
            "Ouvrez Contacts puis filtrez sur Clients ou Fournisseurs, ou utilisez la recherche.",
            "Lors de la création d'un client, renseignez le nom, le téléphone, le solde initial et le plafond de crédit (0 = illimité).",
            "Cliquez sur le nom d'un contact pour ouvrir sa fiche détaillée, consulter ses mouvements ou modifier ses informations.",
            "Un contact lié à des opérations existantes ne peut pas être supprimé tant que son historique n'est pas traité (intégrité comptable).",
        ],
        "ar_usage": [
            "افتح جهات الاتصال ثم صفِّ بين العملاء والموردين أو استخدم البحث.",
            "عند إنشاء عميل، أدخل الاسم ورقم الهاتف والرصيد الافتتاحي وسقف الائتمان (0 = غير محدود).",
            "انقر على اسم العميل أو المورد لفتح بطاقته التفصيلية ومراجعة حركاته أو تعديل بياناته.",
            "لا يمكن حذف جهة اتصال مرتبطة بفواتير أو دفعات قائمة حفاظًا على سلامة الحسابات.",
        ],
        "fr_example": "Un client avec solde négatif dispose d'une avance (crédit en sa faveur) ; elle apparaît séparément des créances dans le bilan SCF.",
        "ar_example": "العميل ذو الرصيد السالب لديه تسبيق لصالحه، ويظهر منفصلاً عن الديون المستحقة في الميزانية المحاسبية SCF.",
    },
    "3-2": {
        "fr_title": "Import Excel des clients",
        "ar_title": "استيراد العملاء من ملفات Excel",
        "fr_summary": "Importez un ou plusieurs fichiers Excel clients (/contacts/clients/import-excel) avec prévisualisation obligatoire avant validation en base.",
        "ar_summary": "يمكن استيراد ملف واحد أو عدة ملفات Excel للعملاء (/contacts/clients/import-excel) مع معاينة إلزامية قبل الحفظ النهائي.",
        "fr_usage": [
            "Allez dans Contacts → Import Excel (/contacts/clients/import-excel).",
            "Sélectionnez un ou plusieurs fichiers .xlsx puis lancez la prévisualisation.",
            "Contrôlez chaque fiche prévisualisée (nom, solde final, avertissements éventuels et détection de doublons dans le lot).",
            "Validez l'import uniquement après vérification ; vous pouvez aussi importer ou écarter une fiche individuellement depuis l'aperçu.",
        ],
        "ar_usage": [
            "اذهب إلى جهات الاتصال ← استيراد Excel (/contacts/clients/import-excel).",
            "اختر ملف .xlsx واحدًا أو أكثر ثم شغّل المعاينة.",
            "راجع كل بطاقة (الاسم، الرصيد النهائي، التنبيهات وأي أسماء مكررة داخل الدفعة).",
            "أكد الاستيراد بعد التحقق فقط؛ ويمكن استيراد أو تجاهل بطاقة واحدة من المعاينة.",
        ],
        "fr_example": "Si le même nom de client apparaît deux fois dans les fichiers sélectionnés, la prévisualisation signale le doublon avant toute écriture.",
        "ar_example": "إذا تكرر اسم العميل مرتين في الملفات المختارة، تنبهك المعاينة قبل تسجيل أي بيانات في القاعدة.",
    },
    "4-1": {
        "fr_title": "Ventes comptant et crédit",
        "ar_title": "المبيعات النقدية وبالآجل",
        "fr_summary": "Enregistrez des ventes à une ou plusieurs lignes (/operations/new?mode=vente). Les totaux sont arrondis ligne par ligne au centime (ROUND_HALF_EVEN), identiques entre l'écran et le serveur.",
        "ar_summary": "سجّل عمليات البيع بسطر واحد أو عدة أسطر (/operations/new?mode=vente). تُقرّب المبالغ لكل سطر إلى السنتيم (ROUND_HALF_EVEN) بنفس القاعدة في الواجهة والخادم.",
        "fr_usage": [
            "Appuyez sur Ctrl+N (ou Opérations → Ajouter → Vente) et choisissez le client et le mode de règlement (comptant ou crédit).",
            "Ajoutez les lignes produit/quantité/prix. Sur le clavier, Entrée passe de l'article → quantité → prix → nouvelle ligne.",
            "Si le client a un plafond de crédit, le badge affiche en direct l'encours, le disponible ou une alerte de dépassement.",
            "En cas de dépassement, l'enregistrement est refusé (HTTP 422) en conservant toutes vos lignes et notes, sauf si vous cochez l'autorisation exceptionnelle.",
        ],
        "ar_usage": [
            "اضغط Ctrl+N (أو العمليات ← إضافة ← بيع) واختر العميل وطريقة الدفع (نقدًا أو بالآجل).",
            "أضف أسطر المنتج والكمية والسعر؛ ومفتاح Enter ينقلك تلقائيًا من المادة ← الكمية ← السعر ← سطر جديد.",
            "إذا كان للعميل سقف ائتمان، تعرض الشارة الرصيد الحالي والمتاح أو تنبيه التجاوز فورًا.",
            "عند تجاوز السقف يُرفض الحفظ (HTTP 422) مع الاحتفاظ بكل الأسطر والملاحظات، ما لم يتم تفعيل الاستثناء.",
        ],
        "fr_example": "Deux lignes à 5,004 DA totalisent 10,00 DA (5,00 + 5,00) et non 10,01 DA, conformément à la règle d'arrondi comptable par ligne.",
        "ar_example": "سطران بقيمة 5,004 دج لكل منهما يساويان 10,00 دج (5,00 + 5,00) وليس 10,01 دج وفق قاعدة التقريب لكل سطر.",
    },
    "4-2": {
        "fr_title": "Achats fournisseurs et stock",
        "ar_title": "مشتريات الموردين والمخزون",
        "fr_summary": "Chaque achat (/operations/new?mode=achat) alimente immédiatement le stock et recalcule le coût moyen pondéré (PAMP) de la matière première ou du produit acheté.",
        "ar_summary": "كل عملية شراء (/operations/new?mode=achat) تزيد المخزون فورًا وتُعيد حساب متوسط التكلفة المرجّح (PAMP).",
        "fr_usage": [
            "Ouvrez Opérations → Ajouter → Achat et sélectionnez le fournisseur et la date.",
            "Saisissez chaque article, sa quantité (unités supportées : kg, t/tonne, etc.) et le prix unitaire.",
            "Enregistrez le bon. Un achat déjà lié à un paiement fournisseur est protégé contre les modifications ou suppressions incohérentes.",
            "Pour corriger un achat erroné, ouvrez son écran d'édition depuis le journal des Opérations : une quantité négative est refusée (HTTP 422) en gardant vos saisies.",
        ],
        "ar_usage": [
            "افتح العمليات ← إضافة ← شراء واختر المورد والتاريخ.",
            "أدخل كل مادة والكمية (الوحدات المدعومة: kg، t/طن، إلخ) وسعر الوحدة.",
            "احفظ الوصل. المشتريات المرتبطة بدفعات مورد محمية ضد التعديل أو الحذف غير المتناسق.",
            "لتصحيح وصل شراء خاطئ، افتحه من سجل العمليات؛ الكميات السالبة مرفوضة (HTTP 422) مع بقاء بياناتك في النموذج.",
        ],
        "fr_example": "L'achat de 10 kg à 100 DA suivis de 10 kg à 120 DA porte le PAMP moyen en stock à 110 DA/kg.",
        "ar_example": "شراء 10 كغ بـ 100 دج ثم 10 كغ بـ 120 دج يجعل متوسط التكلفة 110 دج/كغ.",
    },
    "4-3": {
        "fr_title": "Versements et acomptes clients",
        "ar_title": "المدفوعات والتسبيقات (العربون)",
        "fr_summary": "Enregistrez un règlement client (/operations/new?mode=versement ou ?mode=avance) affecté soit automatiquement (FIFO sur les plus anciennes créances), soit à une vente précise.",
        "ar_summary": "سجّل دفعات العملاء (/operations/new?mode=versement أو ?mode=avance) بالتوزيع التلقائي على أقدم الديون (FIFO) أو بربطها بفاتورة محددة.",
        "fr_usage": [
            "Choisissez le client et le type d'encaissement : Versement ou Avance (acompte).",
            "Saisissez le montant et la date ; laissez l'affectation vide pour le FIFO automatique, ou choisissez une créance précise.",
            "Si le montant payé dépasse la dette actuelle, le surplus devient un solde créditeur (avance client) sans bloquer le suivi.",
            "Toute modification ou annulation d'un versement met automatiquement à jour le reste dû de la vente et le solde client.",
        ],
        "ar_usage": [
            "اختر العميل ونوع العملية: دفعة (Versement) أو تسبيق/عربون (Avance).",
            "أدخل المبلغ والتاريخ؛ اترك التخصيص فارغًا للتوزيع التلقائي FIFO أو اختر فاتورة بعينها.",
            "إذا تجاوز المبلغ الدين الحالي، يُسجَّل الفائض كرصيد تسبيق للعميل دون خطأ.",
            "أي تعديل أو إلغاء لدفعة يُحدِّث تلقائيًا المبلغ المتبقي في الفاتورة ورصيد العميل.",
        ],
        "fr_example": "Vente à crédit 100 DA → avance 40 DA (reste 60 DA) → versement 80 DA (avance nette 20 DA) → annulation du versement (reste 60 DA).",
        "ar_example": "بيع بـ 100 دج ← تسبيق 40 دج (متبقي 60 دج) ← دفعة 80 دج (رصيد دائن 20 دج) ← إلغاء الدفعة (يعود المتبقي 60 دج).",
    },
    "4-4": {
        "fr_title": "Édition, annulation et impression PDF",
        "ar_title": "التعديل والإلغاء وطباعة PDF",
        "fr_summary": "Depuis Opérations (/operations) ou une fiche client, vous pouvez modifier, supprimer ou imprimer vos bons et relevés de compte en PDF.",
        "ar_summary": "من صفحة العمليات (/operations) أو بطاقة العميل يمكنك تعديل الوصولات أو حذفها أو طباعتها بصيغة PDF.",
        "fr_usage": [
            "Cliquez sur l'icône crayon pour modifier une opération (ou double-cliquez sur la ligne). Une vente liée à des versements doit d'abord avoir ses paiements retirés.",
            "Un clic droit sur une ligne (ou appui long sur mobile) ouvre le menu contextuel rapide : Consulter, Voir, Imprimer, Modifier, Supprimer.",
            "Cliquez sur l'icône imprimante pour ouvrir le bon (/print/...) ou depuis la fiche client pour éditer son relevé de compte PDF.",
            "En impression multipage, l'en-tête du tableau se répète automatiquement et chaque ligne reste entière (avec cadre Cachet & Signature en bas).",
        ],
        "ar_usage": [
            "انقر على أيقونة القلم للتعديل (أو انقر نقرًا مزدوجًا على السطر). لتعديل هيكل فاتورة مرتبطة بدفعات، يجب إزالة الدفعات أولاً.",
            "النقر بالزر الأيمن (أو الضغط المطوّل على الهاتف) يفتح القائمة السريعة: عرض، طباعة، تعديل، حذف.",
            "انقر على أيقونة الطابعة لفتح الوصل (/print/...) أو من بطاقة العميل لاستخراج كشف الحساب بصيغة PDF.",
            "في الطباعة متعددة الصفحات، يتكرر عنوان الجدول تلقائيًا وتبقى كل صفوفه متماسكة مع خانة الختم والتوقيع أسفل الوثيقة.",
        ],
        "fr_example": "Filtrer /operations par type (Toutes, Achats, Ventes, Versements), date ou nom permet de retrouver rapidement une pièce avant réimpression.",
        "ar_example": "تصفية /operations حسب النوع أو التاريخ أو الاسم تساعدك في إيجاد أي وصل بسرعة قبل إعادة طباعته.",
    },
    "5-1": {
        "fr_title": "Catalogue et alertes de stock",
        "ar_title": "دليل المنتجات وتنبيهات المخزون",
        "fr_summary": "La page Produits (/catalog) gère séparément les matières premières (coût moyen PAMP) et les produits finis (prix de vente et stock disponible).",
        "ar_summary": "تدير صفحة المنتجات (/catalog) المواد الأولية (بمتوسط التكلفة) والمنتجات الجاهزة (بسعر البيع والكمية المتاحة).",
        "fr_usage": [
            "Créez ou modifiez une matière première ou un produit fini depuis Produits (/catalog).",
            "Renseignez l'unité, le prix de vente et le seuil d'alerte minimum.",
            "Lorsque la quantité passe sous le seuil d'alerte, l'article est signalé afin de planifier le réapprovisionnement.",
            "Les articles déjà utilisés dans des ventes, achats ou productions ne sont pas supprimés afin de préserver l'historique.",
        ],
        "ar_usage": [
            "أنشئ أو عدّل مادة أولية أو منتجًا جاهزًا من صفحة المنتجات (/catalog).",
            "أدخل الوحدة وسعر البيع وحد التنبيه الأدنى.",
            "عندما تنخفض الكمية عن حد التنبيه، يظهر تنبيه للتزود من جديد.",
            "المواد المرتبطة بعمليات بيع أو شراء أو إنتاج لا يمكن حذفها لحماية السجل.",
        ],
        "fr_example": "La modification du prix de vente d'un produit s'applique uniquement aux nouvelles ventes ; les anciennes factures conservent leur prix historique.",
        "ar_example": "تعديل سعر البيع يُطبّق على المبيعات الجديدة فقط، وتبقى الفواتير القديمة محتفظة بأسعارها الأصلية.",
    },
    "5-2": {
        "fr_title": "Production et recettes réutilisables",
        "ar_title": "الإنتاج والوصفات المحفوظة",
        "fr_summary": "Le module Production (/production) transforme des matières premières en produits finis en calculant et figeant le coût de revient réel du lot.",
        "ar_summary": "يحوّل قسم الإنتاج (/production) المواد الأولية إلى منتجات جاهزة مع حساب وتثبيت التكلفة الفعلية لكل دفعة.",
        "fr_usage": [
            "Ouvrez Outils → Production → Nouvelle production (/production/new).",
            "Choisissez le produit fini, la quantité produite, la date et ajoutez chaque matière première consommée (ou chargez une recette existante).",
            "Cochez la sauvegarde de recette si vous souhaitez réutiliser la même composition plus tard.",
            "La validation déduit les matières premières, augmente le produit fini et fige le coût de revient ; supprimer un lot restaure exactement les stocks.",
        ],
        "ar_usage": [
            "افتح الأدوات ← الإنتاج ← إنتاج جديد (/production/new).",
            "اختر المنتج النهائي والكمية وتاريخ الإنتاج والمواد الأولية المستهلكة (أو حمّل وصفة محفوظة).",
            "فعّل خيار حفظ الوصفة لإعادة استخدام نفس التركيبة لاحقًا.",
            "يخصم الحفظ المواد الأولية ويزيد المنتج الجاهز ويثبّت التكلفة؛ وحذف الدفعة يعيد المخزون بدقة.",
        ],
        "fr_example": "Si vous consommez 4,5 kg de matière première pour fabriquer un lot puis supprimez ce lot, les 4,5 kg reviennent immédiatement en stock.",
        "ar_example": "إذا استهلكت دفعة إنتاج 4,5 كغ من مادة أولية ثم حذفت الدفعة، تعود الكمية فورًا إلى المخزون.",
    },
    "6-1": {
        "fr_title": "Dépenses, agenda et espace bons",
        "ar_title": "المصاريف والأجندة ومساحة الوصولات",
        "fr_summary": "Le menu Outils rassemble trois utilitaires quotidiens : suivi des dépenses, agenda type Google Calendar (/agenda) et bibliothèque de documents PDF.",
        "ar_summary": "تجمع قائمة الأدوات ثلاث وسائل يومية: المصاريف، الأجندة الشبيهة بـ Google Calendar (/agenda)، ومكتبة ملفات PDF.",
        "fr_usage": [
            "Dépenses (/expenses) : saisissez les charges (électricité, carburant, loyer, etc.) prises en compte dans le calcul du résultat.",
            "Agenda (/agenda) : planifiez vos événements par date et heure sur grille 24h (vues Jour, Semaine, Mois, Planning), récurrences, lieu, durée, drag-and-drop, import/export .ics/.csv et impression.",
            "Espace bons (/bons) : recherchez et consultez les documents générés par l'ERP et importez/supprimez vos propres fichiers PDF.",
            "Sur /agenda, les raccourcis c (créer), t (aujourd'hui), d/w/m/a (vues) et j/k (navigation) sont actifs hors champs texte.",
        ],
        "ar_usage": [
            "المصاريف (/expenses): سجّل المصاريف العامة (كهرباء، وقود، كراء...) الداخلة في حساب صافي الربح.",
            "الأجندة (/agenda): نظّم الأحداث بالتاريخ والساعة على شبكة 24 ساعة (يوم، أسبوع، شهر، تخطيط) مع التكرار والمكان والمدة والسحب والإفلات والاستيراد/التصدير .ics/.csv والطباعة.",
            "مساحة الوصولات (/bons): ابحث عن الوصولات الصادرة من النظام وارفع أو احذف ملفات PDF الخاصة بك.",
            "داخل /agenda، اختصارات c وt وd/w/m/a وj/k تعمل خارج حقول الكتابة.",
        ],
        "fr_example": "Importer un bon fournisseur scanné au format PDF dans /bons permet de le retrouver depuis la recherche unifiée par nom.",
        "ar_example": "رفع وصل مورد ممسوح ضوئيًا بصيغة PDF داخل /bons يتيح الوصول إليه سريعًا عبر البحث.",
    },
    "6-2": {
        "fr_title": "Rapports et comptabilité SCF",
        "ar_title": "التقارير والمحاسبة SCF",
        "fr_summary": "Suivez les marges, exportez vos journaux et contrôlez le bilan SCF (/accounting/scf) équilibré actif/passif sans compensation trompeuse entre tiers.",
        "ar_summary": "تابع الهوامش وصدّر السجلات وراجع الميزانية المحاسبية SCF (/accounting/scf) المتوازنة بين الأصول والخصوم دون مقاصة مضللة بين الأطراف.",
        "fr_usage": [
            "Rapports (/reports) : consultez la synthèse et exportez les données en Excel (.xlsx) ou CSV (dont marge brute).",
            "Comptabilité SCF (/accounting/scf) : ouvrez l'onglet Bilan pour vérifier l'égalité stricte Total Actif = Total Passif.",
            "Les soldes débiteurs et créditeurs sont ventilés par tiers distincts : Créances Clients vs Avances Clients (411), Dettes Fournisseurs vs Avances Fournisseurs (401).",
            "Exportez la balance (/accounting/balance/export) ou le fichier SCF complet (/accounting/scf/export-excel) pour le comptable.",
        ],
        "ar_usage": [
            "التقارير (/reports): راجع الملخص وصدّر البيانات بصيغة Excel (.xlsx) أو CSV (بما في ذلك هامش الربح).",
            "المحاسبة SCF (/accounting/scf): افتح تبويب الميزانية للتأكد من تطابق مجموع الأصول ومجموع الخصوم.",
            "تُعرض الأرصدة المدينة والدائنة مفصولة لكل طرف: مستحقات العملاء مقابل تسبيقاتهم (411)، وديون الموردين مقابل تسبيقاتهم (401).",
            "صدّر ميزان المراجعة (/accounting/balance/export) أو ملف SCF الكامل (/accounting/scf/export-excel) للمحاسب.",
        ],
        "fr_example": "Un client A qui doit 13,25 DA et un client B qui a avancé 5,03 DA apparaissent chacun sur leur ligne (+13,25 en créances et +5,03 en avances), jamais fusionnés en 8,22.",
        "ar_example": "عميل (أ) مدين بـ 13,25 دج وعميل (ب) له تسبيق 5,03 دج يظهران في سطرين منفصلين (+13,25 و+5,03) وليس في صافٍ واحد 8,22.",
    },
    "6-3": {
        "fr_title": "Administration, sauvegardes et audit",
        "ar_title": "الإدارة والنسخ الاحتياطي وسجل الرقابة",
        "fr_summary": "Réservé au rôle administrateur (/admin) : gestion des comptes, sauvegardes PostgreSQL, journal d'audit, statut système et réglages de l'Assistant IA.",
        "ar_summary": "قسم مخصص للمدير (/admin): إدارة الحسابات، النسخ الاحتياطي، سجل الرقابة، حالة النظام وإعدادات المساعد الذكي.",
        "fr_usage": [
            "Utilisateurs & rôles : créez des comptes et attribuez le rôle adapté (les rôles inconnus sont restreints en lecture seule par sécurité).",
            "Sauvegardes : configurez l'heure, la rétention (en nombre entier de jours) et le dossier de synchronisation, vérifiez les archives et restaurez si besoin. Modifier la seule rétention conserve les autres réglages.",
            "Journal d'audit & statut système : consultez les connexions, erreurs, requêtes lentes (> 300 ms) et mouvements de stock ; exportez en CSV si nécessaire.",
            "Assistant IA : configurez le modèle (Gemini ou Ollama) et testez la clé API depuis le bouton de test dédié.",
        ],
        "ar_usage": [
            "المستخدمون والصلاحيات: أنشئ الحسابات وحدد الدور المناسب (أي دور غير معروف يُقيّد تلقائيًا للقراءة فقط).",
            "النسخ الاحتياطي: اضبط التوقيت ومدة الاحتفاظ (عدد أيام صحيح) ومجلد المزامنة، وتحقق من النسخ أو استرجعها عند الحاجة. تعديل مدة الاحتفاظ وحدها يحافظ على باقي الإعدادات.",
            "سجل الرقابة وحالة النظام: راجع عمليات الدخول والأخطاء والاستعلامات البطيئة (>300ms) وحركات المخزون مع إمكانية التصدير.",
            "المساعد الذكي: اضبط النموذج (Gemini أو Ollama) واختبر مفتاح API مباشرة.",
        ],
        "fr_example": "Avant toute mise à jour importante, déclenchez une sauvegarde puis lancez sa vérification d'intégrité SHA-256.",
        "ar_example": "قبل أي تحديث مهم، أنشئ نسخة احتياطية ثم شغّل التحقق من سلامتها عبر SHA-256.",
    },
    "6-4": {
        "fr_title": "Raccourcis clavier réels",
        "ar_title": "اختصارات لوحة المفاتيح الفعلية",
        "fr_summary": "Liste exacte des raccourcis implémentés dans shortcuts.js, forms.js, dashboard.js et _scripts_core.html (les touches Alt sont actives hors zones de saisie).",
        "ar_summary": "القائمة الفعلية الدقيقة للاختصارات المفعّلة في shortcuts.js وforms.js وdashboard.js و_scripts_core.html (مفاتيح Alt تعمل خارج حقول الكتابة).",
        "fr_usage": [
            "Ctrl + K ou Ctrl + Shift + F : ouvrir la recherche rapide globale (Ctrl + F focalise la recherche de la page).",
            "Ctrl + J (ou / hors champ texte) : placer le curseur dans l'Assistant IA.",
            "Ctrl + N / Alt + S : nouvelle vente ; Alt + B : achat ; Alt + P : paiement ; Alt + R : production ; Alt + D : dépense ; Alt + A : ajout rapide.",
            "Alt + M : nouveau client ; Alt + F : fournisseur ; Alt + K : produit catalogue ; Alt + N : agenda.",
            "Alt + O : opérations ; Alt + C : contacts ; Alt + U : fournisseurs ; Alt + X : rapports ; Alt + H : espace bons (ou Ctrl + B) ; Alt + G : admin.",
            "Ctrl + S ou Ctrl + Entrée : valider le formulaire visible actif (hors /agenda pour Ctrl+S).",
            "F1, ? ou Alt + / : ouvrir l'aide raccourcis ; F2 : focus sélecteur client ; 1 / 2 / 3 sur Ajout rapide.",
            "Entrée sur les lignes vente/achat : passer de l'article → quantité → prix → nouvelle ligne ; Échap ferme les modales/tiroirs.",
        ],
        "ar_usage": [
            "Ctrl + K أو Ctrl + Shift + F: فتح البحث السريع الشامل (و Ctrl + F للبحث داخل الصفحة).",
            "Ctrl + J (أو / خارج حقول الكتابة): التركيز على شريط المساعد الذكي.",
            "Ctrl + N / Alt + S: بيع جديد؛ Alt + B: شراء؛ Alt + P: دفعة؛ Alt + R: إنتاج؛ Alt + D: مصاريف؛ Alt + A: إضافة سريعة.",
            "Alt + M: عميل جديد؛ Alt + F: مورد؛ Alt + K: منتج؛ Alt + N: الأجندة.",
            "Alt + O: العمليات؛ Alt + C: جهات الاتصال؛ Alt + U: الموردون؛ Alt + X: التقارير؛ Alt + H: الوصولات (أو Ctrl + B)؛ Alt + G: الإدارة.",
            "Ctrl + S أو Ctrl + Enter: إرسال النموذج الظاهر النشط (باستثناء /agenda لـ Ctrl+S).",
            "F1 أو ? أو Alt + /: فتح نافذة الاختصارات؛ F2: التركيز على قائمة العميل؛ 1 / 2 / 3 في الإضافة السريعة.",
            "Enter في أسطر البيع والشراء: المادة ← الكمية ← السعر ← سطر جديد؛ Esc لإغلاق النوافذ المنبثقة.",
        ],
        "fr_example": "Pour saisir une vente sans souris : Ctrl+N (ou Alt+S) → F2 (client) → Entrée entre article, quantité, prix et nouvelle ligne → Ctrl+S pour enregistrer.",
        "ar_example": "لإدخال فاتورة دون فأرة: Ctrl+N (أو Alt+S) ← F2 (العميل) ← Enter بين المادة والكمية والسعر والسطر الجديد ← Ctrl+S للحفظ.",
    },
    "6-5": {
        "fr_title": "Dépannage rapide",
        "ar_title": "حل المشاكل الشائعة بسرعة",
        "fr_summary": "Solutions directes aux incidents courants rencontrés au quotidien.",
        "ar_summary": "حلول مباشرة لأكثر الحالات اليومية شيوعًا.",
        "fr_usage": [
            "Erreur de connexion base / page indisponible : vérifiez que PostgreSQL est démarré puis consultez Paramètres & supervision → Erreurs.",
            "Vente ou édition d'achat refusée (HTTP 422) : lisez l'encadré rouge en haut du formulaire ; vos lignes et notes sont conservées pour correction immédiate.",
            "Impossible de supprimer un client/produit/achat : vérifiez s'il est encore lié à un versement, une vente ou un lot de production.",
            "Pastille réseau rouge (conflit) : une opération hors-ligne a été rejetée par le serveur ; vérifiez la quantité en stock ou l'existence du tiers avant de relancer.",
            "Mise à jour visuelle invisible (CSS/JS) : forcez le rechargement (Ctrl+Shift+R) ; sur le bureau, vérifiez que le raccourci pointe vers le bon dossier d'installation.",
        ],
        "ar_usage": [
            "خطأ اتصال بقاعدة البيانات: تأكد من تشغيل خدمة PostgreSQL ثم راجع قسم الأخطاء في صفحة الإدارة.",
            "رفض حفظ بيع أو تعديل شراء (HTTP 422): اقرأ رسالة الخطأ الحمراء أعلى النموذج؛ تبقى أسطرك وملاحظاتك محفوظة لتصحيحها فورًا.",
            "تعذّر حذف عميل أو منتج أو شراء: تحقق مما إذا كان مرتبطًا بدفعة أو فاتورة أو عملية إنتاج أخرى.",
            "شارة الشبكة حمراء (تعارض): عملية دون اتصال رُفضت من الخادم؛ راجع كمية المخزون أو الطرف قبل إعادة المحاولة.",
            "عدم ظهور تحديثات الواجهة (CSS/JS): حدّث الصفحة بقوة (Ctrl+Shift+R)، وعلى سطح المكتب تأكد من أن الاختصار يشير للمجلد الصحيح.",
        ],
        "fr_example": "Pour l'Assistant IA, utilisez Paramètres & supervision → Tester la clé afin de distinguer une clé invalide/révoquée d'une coupure réseau.",
        "ar_example": "بالنسبة للمساعد الذكي، استخدم زر اختبار المفتاح في الإدارة للتفريق بين مفتاح غير صالح وانقطاع الشبكة.",
    },
}


def _render_chapter_html(chapter_id: str, data: dict[str, Any]) -> str:
    esc = html.escape
    fr_title = esc(str(data["fr_title"]))
    ar_title = esc(str(data["ar_title"]))
    fr_summary = esc(str(data.get("fr_summary", "")))
    ar_summary = esc(str(data.get("ar_summary", "")))
    fr_example = esc(str(data.get("fr_example", "")))
    ar_example = esc(str(data.get("ar_example", "")))
    cid = esc(chapter_id)

    fr_steps = "".join(f"<li class='mb-2'>{esc(str(item))}</li>" for item in data.get("fr_usage", []))
    ar_steps = "".join(f"<li class='mb-2'>{esc(str(item))}</li>" for item in data.get("ar_usage", []))

    return f"""
<div class="lang-fr">
  <h3>{fr_title} <span class="badge bg-secondary bg-opacity-25 text-body fw-normal ms-2" style="font-size:0.7rem;">{cid}</span></h3>
  <p class="manual-summary">{fr_summary}</p>
  <h4 class="manual-section-title"><i class="bi bi-list-check me-2"></i>Comment faire</h4>
  <ol class="manual-steps">{fr_steps}</ol>
  <div class="book-callout">
    <strong>Exemple / Repère :</strong> {fr_example}
  </div>
</div>
<div class="lang-ar" dir="rtl" style="display:none; text-align:right;">
  <h3>{ar_title} <span class="badge bg-secondary bg-opacity-25 text-body fw-normal me-2" style="font-size:0.7rem;">{cid}</span></h3>
  <p class="manual-summary">{ar_summary}</p>
  <h4 class="manual-section-title"><i class="bi bi-list-check ms-2"></i>طريقة الاستخدام</h4>
  <ol class="manual-steps">{ar_steps}</ol>
  <div class="book-callout book-callout-rtl">
    <strong>مثال / ملاحظة :</strong> {ar_example}
  </div>
</div>
""".strip()


def enrich_chapter_content(chapter_id: str, original_html: str = "") -> str:
    """Render clean bilingual HTML for a documented manual chapter (no filler boilerplate)."""
    clean_id = chapter_id.strip()
    data = SPECIFIC_CHAPTER_DATA.get(clean_id)
    if not data:
        return original_html
    return _render_chapter_html(clean_id, data)


@router.get("/manual/chapter/{chapter_id}", response_class=HTMLResponse)
async def get_manual_chapter(request: Request, chapter_id: str):
    """Serve a bilingual user manual chapter as HTML (authenticated users only)."""
    if not get_current_user(request):
        raise HTTPException(status_code=401, detail="Authentification requise.")
    clean_id = chapter_id.strip()
    if clean_id not in SPECIFIC_CHAPTER_DATA:
        raise HTTPException(status_code=404, detail="Chapitre introuvable")
    return _render_chapter_html(clean_id, SPECIFIC_CHAPTER_DATA[clean_id])
