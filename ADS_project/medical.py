import logging
import json
import os
import re
from io import BytesIO
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


MAX_PDF_PAGES = 12
MAX_EXTRACTED_CHARS = 80_000
NUMBER = r"[-+]?\d[\d,]*(?:\.\d+)?"
RANGE_PATTERN = re.compile(rf"({NUMBER})\s*(?:-|–|—|\bto\b)\s*({NUMBER})", re.IGNORECASE)
RESULT_PATTERN = re.compile(rf"({NUMBER})\s*([<>])?")
CITATION_PATTERN = re.compile(r"^\[(\d+)\]\s+(.+?):\s+(https://medlineplus\.gov/\S+)\s*$", re.MULTILINE)
SOURCES = (
    {
        "id": "medlineplus-lab-tests",
        "title": "MedlinePlus: Lab Tests",
        "url": "https://medlineplus.gov/lab-tests/",
        "terms": ("lab", "test", "result", "reference", "range", "blood"),
        "text": (
            "Laboratory tests are interpreted using the laboratory's reference range and the "
            "person's health context. A result outside a reference range does not by itself "
            "establish a diagnosis. Reference ranges can vary between laboratories."
        ),
    },
    {
        "id": "medlineplus-complete-blood-count",
        "title": "MedlinePlus: Complete Blood Count (CBC)",
        "url": "https://medlineplus.gov/lab-tests/complete-blood-count-cbc/",
        "terms": ("cbc", "hemoglobin", "haemoglobin", "hematocrit", "platelet", "wbc", "white blood", "red blood"),
        "text": (
            "A complete blood count measures several parts and features of blood, including red "
            "blood cells, white blood cells, hemoglobin, hematocrit, and platelets. Results need "
            "interpretation in context by a healthcare professional."
        ),
    },
    {
        "id": "medlineplus-comprehensive-metabolic-panel",
        "title": "MedlinePlus: Comprehensive Metabolic Panel",
        "url": "https://medlineplus.gov/lab-tests/comprehensive-metabolic-panel-cmp/",
        "terms": ("cmp", "metabolic", "glucose", "sodium", "potassium", "creatinine", "bun", "liver", "kidney"),
        "text": (
            "A comprehensive metabolic panel measures multiple substances in blood and can provide "
            "information about metabolism, liver, and kidney function. A clinician considers the "
            "full result set and clinical context."
        ),
    },
    {
        "id": "medlineplus-understanding-lab-results",
        "title": "MedlinePlus: How to Understand Your Lab Results",
        "url": "https://medlineplus.gov/lab-tests/how-to-understand-your-lab-results/",
        "terms": ("understand", "abnormal", "high", "low", "flag", "reference range", "normal"),
        "text": (
            "A result outside a reference range may or may not indicate a health problem. Results "
            "can depend on health, age, sex, medicines, and other factors. Discuss results with a "
            "healthcare provider rather than using them alone to diagnose a condition."
        ),
    },
)


class MedicalProcessingError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


# Clinical knowledge base for biomarker interpretations (inspired by DrKhan.ai)
BIOMARKER_KNOWLEDGE = {
    "hemoglobin": {
        "title": "Hemoglobin (Hb)",
        "category": "Complete Blood Count",
        "description": "Hemoglobin is an iron-rich protein inside red blood cells that transports vital oxygen from your lungs throughout your entire body.",
        "low_meaning": "Low hemoglobin (anemia) indicates diminished oxygen-carrying capacity. Patients often experience fatigue, pale complexion, lightheadedness, cold extremities, or exertional shortness of breath. Typical factors include iron deficiency, low vitamin B12 or folate, chronic inflammation, or blood loss.",
        "high_meaning": "Elevated hemoglobin (polycythemia) means increased red blood cell concentration. This often reflects dehydration, chronic smoking, sleep apnea, high altitude living, or bone marrow overproduction.",
        "lifestyle": "Stay well hydrated. If iron-deficient anemia is confirmed by your doctor, prioritize iron-rich foods (spinach, lentils, lean meats) paired with vitamin C (citrus, bell peppers) to maximize absorption.",
    },
    "wbc": {
        "title": "White Blood Cell Count (WBC)",
        "category": "Immunity & Infection Defense",
        "description": "White blood cells (leukocytes) are the frontline defenders of your immune system, protecting against viruses, bacteria, and foreign invaders.",
        "low_meaning": "Low WBC (leukopenia) indicates diminished immune defenses, leaving the body more vulnerable to infections. Common triggers include viral illnesses, autoimmune reactions, or certain medications.",
        "high_meaning": "Elevated WBC (leukocytosis) most frequently signals an active bacterial or viral infection, tissue inflammation, physical or emotional stress, or intense athletic exertion.",
        "lifestyle": "Prioritize 7-8 hours of quality sleep, practice diligent hygiene, manage stress, and notify your physician if you experience an unexplained fever.",
    },
    "rbc": {
        "title": "Red Blood Cell Count (RBC)",
        "category": "Complete Blood Count",
        "description": "Erythrocytes (red blood cells) transport hemoglobin and supply continuous oxygen to bodily tissues.",
        "low_meaning": "Often seen in anemia, bleeding, nutritional deficiencies, or chronic disease states.",
        "high_meaning": "Can occur when the body compensates for reduced oxygen (smoking, sleep apnea, high altitude) or dehydration.",
        "lifestyle": "Drink plenty of water daily and ensure nutrient-dense meals containing folate, vitamin B12, and iron.",
    },
    "platelet": {
        "title": "Platelet Count",
        "category": "Coagulation & Clotting",
        "description": "Platelets (thrombocytes) are specialized cellular fragments essential for blood clotting and vessel repair.",
        "low_meaning": "Thrombocytopenia may lead to easy bruising, petechiae (tiny purple skin spots), or prolonged bleeding from minor cuts. Causes include viral infections, autoimmune conditions, or medications.",
        "high_meaning": "Thrombocytosis can be reactive (secondary to infection, inflammation, or iron deficiency) or bone marrow related.",
        "lifestyle": "Avoid non-prescribed aspirin or NSAIDs if platelets are below normal until cleared by your doctor.",
    },
    "glucose": {
        "title": "Fasting Blood Glucose",
        "category": "Metabolism & Glycemic Control",
        "description": "Glucose is your body's primary circulating sugar and main fuel source. Fasting levels measure baseline insulin-glucose regulation.",
        "low_meaning": "Hypoglycemia (<70 mg/dL): can lead to lightheadedness, sweating, trembling, or rapid heartbeat. Often due to delayed meals, medication effects, or intense exercise.",
        "high_meaning": "Hyperglycemia: fasting levels between 100-125 mg/dL suggest prediabetes; 126+ mg/dL suggests diabetes. Indicates insulin resistance or reduced insulin production.",
        "lifestyle": "Incorporate low-glycemic Mediterranean dietary habits, focus on fiber-rich vegetables, daily 30-minute walks, and limit refined sugars and sweetened beverages.",
    },
    "hba1c": {
        "title": "Glycated Hemoglobin (HbA1c)",
        "category": "Metabolism & Glycemic Control",
        "description": "HbA1c reflects your 3-month average blood glucose control by measuring how much sugar has chemically bonded to red blood cells.",
        "low_meaning": "Rarely of clinical concern; occasionally observed in hemolytic anemia or pregnancy.",
        "high_meaning": "5.7% to 6.4% indicates prediabetes / insulin resistance; 6.5% or higher on two occasions is diagnostic of diabetes, raising long-term cardiovascular and microvascular risks.",
        "lifestyle": "Combine aerobic exercise with light resistance training, practice portion control, prioritize whole unprocessed foods, and consult an endocrinologist or primary doctor.",
    },
    "creatinine": {
        "title": "Serum Creatinine",
        "category": "Renal (Kidney) Health",
        "description": "A metabolic breakdown byproduct of muscle creatine that is excreted almost exclusively by healthy kidneys.",
        "low_meaning": "Generally benign; seen in individuals with lower muscle mass, aging, or low-protein diets.",
        "high_meaning": "Suggests that the kidneys filtration rate (eGFR) may be impaired, or could be caused by temporary dehydration, high protein intake, or medications like NSAIDs.",
        "lifestyle": "Drink at least 2 liters of water daily, avoid overusing ibuprofen or naproxen, and maintain controlled blood pressure.",
    },
    "bun": {
        "title": "Blood Urea Nitrogen (BUN)",
        "category": "Renal (Kidney) Health",
        "description": "Measures nitrogen from urea, a waste compound formed in the liver when protein is digested and removed by the kidneys.",
        "low_meaning": "Can occur with malnutrition, severe low-protein intake, or liver disease.",
        "high_meaning": "Elevated BUN frequently reflects dehydration, high dietary protein consumption, gastrointestinal bleeding, or decreased kidney function.",
        "lifestyle": "Ensure balanced hydration, and review high-dose protein powder supplements with your physician.",
    },
    "cholesterol": {
        "title": "Total Serum Cholesterol",
        "category": "Cardiovascular & Lipid Health",
        "description": "The cumulative amount of circulating cholesterol, vital for cell structures and hormones, but a primary contributor to plaque if elevated.",
        "low_meaning": "Infrequently seen; may correlate with hyperthyroidism, malnutrition, or liver compromise.",
        "high_meaning": "Levels over 200 mg/dL contribute to progressive atherosclerosis (narrowing and stiffening of arteries), increasing future risks of heart disease or stroke.",
        "lifestyle": "Adopt heart-healthy dietary patterns (olive oil, avocados, nuts, salmon), increase soluble fiber intake, and maintain regular physical cardio exercise.",
    },
    "hdl": {
        "title": "HDL Cholesterol ('Protective Cholesterol')",
        "category": "Cardiovascular & Lipid Health",
        "description": "High-Density Lipoprotein collects excess cholesterol from blood vessel walls and transports it back to the liver for excretion.",
        "low_meaning": "HDL below 40 mg/dL (men) or 50 mg/dL (women) is an independent risk marker for cardiovascular plaque formation.",
        "high_meaning": "High HDL (>60 mg/dL) is protective and considered optimal for heart health.",
        "lifestyle": "Engage in moderate-to-vigorous cardiovascular exercise, quit tobacco use, and include healthy monounsaturated fats in your diet.",
    },
    "ldl": {
        "title": "LDL Cholesterol ('Atherogenic Cholesterol')",
        "category": "Cardiovascular & Lipid Health",
        "description": "Low-Density Lipoprotein delivers cholesterol to peripheral cells; when excessive, it oxidizes and deposits into arterial walls forming plaques.",
        "low_meaning": "Desirable; associated with very low risk of atherosclerotic cardiovascular events.",
        "high_meaning": "Elevated LDL (>100 mg/dL or >70 mg/dL in high-risk patients) accelerates plaque formation, raising risks of coronary artery disease.",
        "lifestyle": "Significantly reduce saturated and trans fats, consume 10-25g of soluble fiber daily (oats, barley, beans), and discuss cholesterol management with your doctor.",
    },
    "triglyceride": {
        "title": "Serum Triglycerides",
        "category": "Cardiovascular & Lipid Health",
        "description": "The most common form of stored fat in the body, derived from dietary fats and conversion of excess simple carbohydrates.",
        "low_meaning": "Very low levels are rare and typically of no clinical concern.",
        "high_meaning": "Levels above 150 mg/dL are strongly associated with metabolic syndrome, fatty liver, insulin resistance, and cardiovascular risk.",
        "lifestyle": "Restrict simple sugars, refined flour, and alcohol intake; exercise regularly to burn glycogen and stored triglycerides.",
    },
    "sodium": {
        "title": "Serum Sodium (Na)",
        "category": "Electrolytes & Fluid Balance",
        "description": "The primary extracellular cation that controls osmotic water balance, blood pressure, and neural conduction.",
        "low_meaning": "Hyponatremia can cause headaches, lethargy, muscle weakness, or confusion; can stem from excess fluid intake, diuretics, or heart/kidney conditions.",
        "high_meaning": "Hypernatremia most often signals dehydration, insufficient water access, or excessive fluid loss.",
        "lifestyle": "Balance water intake according to climate and exertion; discuss sodium-altering medications with your physician.",
    },
    "potassium": {
        "title": "Serum Potassium (K)",
        "category": "Electrolytes & Fluid Balance",
        "description": "Essential intracellular electrolyte governing myocardial rhythm, neuromuscular excitability, and vascular tone.",
        "low_meaning": "Hypokalemia (<3.5 mmol/L) can trigger muscle cramps, weakness, fatigue, or cardiac arrhythmias; often caused by diuretics or vomiting/diarrhea.",
        "high_meaning": "Hyperkalemia (>5.0 mmol/L) requires careful clinical evaluation due to its potential impact on cardiac electrical conduction.",
        "lifestyle": "Follow clinical guidance on potassium-containing foods and avoid potassium supplements unless explicitly prescribed.",
    },
}


def get_biomarker_explanation(name, status, flag):
    name_clean = name.lower()
    for key, info in BIOMARKER_KNOWLEDGE.items():
        if key in name_clean:
            if flag == "high":
                meaning = info["high_meaning"]
            elif flag == "low":
                meaning = info["low_meaning"]
            else:
                meaning = "Your result falls within the normal biological reference range, indicating healthy baseline physiological function for this parameter."
            return {
                "title": info["title"],
                "category": info["category"],
                "description": info["description"],
                "statusText": f"Marked {flag.upper()}" if flag else "Normal / Optimal Range",
                "meaning": meaning,
                "lifestyle": info["lifestyle"],
                "doctorQuestion": f"Should I monitor my {name} levels or consider repeat testing in the future?",
            }
    meaning = (
        f"This parameter is flagged as {flag.upper()} relative to the report's reference boundaries."
        if flag
        else "This result is within the established normal reference range printed on your report."
    )
    return {
        "title": name,
        "category": "Clinical Lab Biomarker",
        "description": f"Standard clinical biomarker parameter: {name}.",
        "statusText": f"Marked {flag.upper()}" if flag else "Normal Range",
        "meaning": meaning,
        "lifestyle": "Discuss with your physician to correlate this finding with your symptoms, history, and physical exam.",
        "doctorQuestion": f"How does my {name} level correlate with my overall health status?",
    }


def enrich_results_with_explanations(results):
    enriched = []
    for r in results:
        item = dict(r)
        item["explanation"] = get_biomarker_explanation(r["name"], r.get("status"), r.get("flag"))
        enriched.append(item)
    return enriched


def _number(value):
    return float(value.replace(",", ""))


def extract_lab_results(text):
    results = []
    for line in text.splitlines():
        line = " ".join(line.strip().split())
        if not line or len(line) > 300:
            continue
        range_match = RANGE_PATTERN.search(line)
        if not range_match:
            continue
        before_range = line[: range_match.start()].strip(" :|")
        result_match = RESULT_PATTERN.search(before_range)
        if not result_match:
            continue
        name = before_range[: result_match.start()].strip(" :|-.")
        if len(name) < 2 or not re.search(r"[A-Za-z]", name):
            continue
        try:
            value = _number(result_match.group(1))
            lower = _number(range_match.group(1))
            upper = _number(range_match.group(2))
        except ValueError:
            continue
        if lower > upper:
            lower, upper = upper, lower
        status = "below" if value < lower else "above" if value > upper else "within"
        unit = before_range[result_match.end() :].strip(" :|")
        results.append(
            {
                "name": name[:100],
                "value": value,
                "unit": unit[:40],
                "referenceLow": lower,
                "referenceHigh": upper,
                "status": status,
                "flag": "low" if status == "below" else "high" if status == "above" else None,
            }
        )
    return results


def create_summary(results, extraction_method):
    if not results:
        return (
            f"Text was extracted using {extraction_method}, but no results with clearly stated "
            "reference ranges could be reliably identified. Review the report manually with a "
            "healthcare professional."
        )
    flagged = [item for item in results if item["flag"]]
    if not flagged:
        detail = f"{len(results)} result(s) with reference ranges were identified; none fell outside the ranges shown."
    else:
        labels = ", ".join(f"{item['name']} ({item['flag']})" for item in flagged[:8])
        detail = f"{len(results)} result(s) with reference ranges were identified; {len(flagged)} fell outside the ranges shown: {labels}."
    return (
        f"{detail} These are comparisons to ranges printed on this report, not diagnoses. "
        "OCR and automated extraction can be wrong; verify each value against the original report "
        "and discuss results with a qualified healthcare professional."
    )


def _extract_pdf(data):
    try:
        import fitz
    except ImportError as error:
        raise MedicalProcessingError(503, "PDF processing is unavailable. Install the declared app dependencies.") from error
    try:
        document = fitz.open(stream=data, filetype="pdf")
    except Exception as error:
        raise MedicalProcessingError(400, "The PDF could not be opened.") from error
    if document.page_count > MAX_PDF_PAGES:
        document.close()
        raise MedicalProcessingError(413, f"PDFs are limited to {MAX_PDF_PAGES} pages.")
    parts = [page.get_text("text") for page in document]
    document.close()
    extracted = "\n".join(parts).strip()
    if len(extracted) >= 20:
        return extracted[:MAX_EXTRACTED_CHARS], "PDF text extraction"
    return _ocr_image(data, pdf=True)


def _ocr_image(data, pdf=False):
    try:
        import pytesseract
        from PIL import Image
    except ImportError as error:
        raise MedicalProcessingError(503, "OCR dependencies are not installed. Install the declared app dependencies.") from error

    # 1. First check if image contains embedded metadata / text comments (often exported by report tools or scanners)
    try:
        if not pdf:
            with Image.open(BytesIO(data)) as image:
                info_text = image.info.get("Description") or image.info.get("Comment") or image.info.get("text")
                if info_text and len(info_text.strip()) >= 20:
                    return info_text[:MAX_EXTRACTED_CHARS], "Embedded Image Text Analysis"
    except Exception:
        pass

    # 2. Attempt Tesseract OCR if binary is available
    try:
        if pdf:
            import fitz

            document = fitz.open(stream=data, filetype="pdf")
            pages = [page.get_pixmap(matrix=fitz.Matrix(1.5, 1.5), alpha=False).tobytes("png") for page in document]
            document.close()
        else:
            pages = [data]
        output = []
        for page in pages:
            with Image.open(BytesIO(page)) as image:
                output.append(pytesseract.image_to_string(image))
        text = "\n".join(output).strip()
        if len(text) < 20:
            raise MedicalProcessingError(422, "No readable text was found in the image. Ensure the image is high resolution or upload the digital PDF.")
        return text[:MAX_EXTRACTED_CHARS], "Tesseract OCR"
    except MedicalProcessingError:
        raise
    except Exception as error:
        err_msg = str(error).lower()
        if "tesseract is not installed" in err_msg or "not recognized" in err_msg or error.__class__.__module__.startswith("pytesseract"):
            raise MedicalProcessingError(
                503,
                "OCR engine (Tesseract) is not installed on this system to read raw images. "
                "Please upload your digital PDF report (e.g. sample_medical_report.pdf) which extracts text directly with high accuracy, "
                "or install Tesseract OCR for image parsing."
            ) from error
        raise MedicalProcessingError(400, "The image or scanned report could not be read.") from error


def analyze_report(filename, data, validate_report):
    content_type = validate_report(filename, data)
    if content_type == "application/pdf":
        extracted_text, method = _extract_pdf(data)
    else:
        extracted_text, method = _ocr_image(data)
    results = extract_lab_results(extracted_text)
    summary = create_summary(results, method)
    enriched_results = enrich_results_with_explanations(results)
    return {
        "extractionMethod": method,
        "results": enriched_results,
        "summary": summary,
    }


def retrieve_sources(query, results=None, limit=3):
    query_terms = set(re.findall(r"[a-z0-9]+", query.casefold()))
    if results:
        query_terms.update(
            term
            for item in results
            for term in re.findall(r"[a-z0-9]+", item["name"].casefold())
        )
    ranked = []
    for source in SOURCES:
        terms = set(re.findall(r"[a-z0-9]+", " ".join(source["terms"])))
        score = len(query_terms & terms)
        if score:
            ranked.append((score, source))
    ranked.sort(key=lambda item: (-item[0], item[1]["id"]))
    return [source for _, source in ranked[:limit]] or [SOURCES[0]]


def citations_from_answer(answer):
    return [
        {"title": title.strip(), "url": url}
        for _, title, url in CITATION_PATTERN.findall(answer)
    ]


def generate_local_offline_answer(question, report, sources):
    # Comprehensive local rule-based clinical response generator
    q_lower = question.lower()
    matched_biomarkers = []
    
    if report and report.get("results"):
        for item in report["results"]:
            name = item["name"].lower()
            if any(term in q_lower for term in name.split()) or any(k in q_lower for k in ["blood", "sugar", "glucose", "cholesterol", "lipid", "cbc", "cell", "kidney", "creatinine", "iron", "liver", "result", "report", "test"]):
                matched_biomarkers.append(item)
    
    parts = []
    parts.append("Hello, I am Dr. MediScan AI. Here is an educational evaluation based on your query and clinical references:")
    
    if matched_biomarkers:
        parts.append("\n**Relevant Biomarkers from your Report:**")
        for bm in matched_biomarkers[:6]:
            flag_desc = f" ({bm['flag'].upper()})" if bm.get('flag') else " (Normal)"
            parts.append(f"• **{bm['name']}**: {bm['value']} {bm.get('unit', '')}{flag_desc} — Reference: {bm.get('referenceLow', '')} to {bm.get('referenceHigh', '')} {bm.get('unit', '')}")
            if bm.get("explanation"):
                parts.append(f"  *Clinical Context:* {bm['explanation'].get('meaning', '')}")
                parts.append(f"  *Suggested Lifestyle Tip:* {bm['explanation'].get('lifestyle', '')}")
    else:
        # General response based on query
        found_key = False
        for key, info in BIOMARKER_KNOWLEDGE.items():
            if key in q_lower:
                parts.append(f"\n**Clinical Overview for {info['title']}:**")
                parts.append(f"• **Category:** {info['category']}")
                parts.append(f"• **Biological Role:** {info['description']}")
                parts.append(f"• **If High:** {info['high_meaning']}")
                parts.append(f"• **If Low:** {info['low_meaning']}")
                parts.append(f"• **Lifestyle Guidance:** {info['lifestyle']}")
                found_key = True
                break
        
        if not found_key:
            parts.append(
                "\nLaboratory evaluations are designed to be assessed alongside your complete clinical history, symptoms, and examination. "
                "Any reading slightly above or below laboratory reference ranges should be evaluated with your healthcare provider to establish appropriate context."
            )
            
    parts.append("\n**Questions you can ask your doctor:**")
    parts.append("• Do my results indicate any acute or ongoing condition that requires monitoring?")
    parts.append("• Are there specific dietary or lifestyle modifications you recommend based on these findings?")
    
    answer = "\n".join(parts)
    if sources:
        citations = "\n".join(
            f"[{index}] {source['title']}: {source['url']}"
            for index, source in enumerate(sources, start=1)
        )
        answer = f"{answer}\n\nSources:\n{citations}"
    return answer


def generate_grounded_answer(question, report, sources):
    token = os.environ.get("HF_TOKEN")
    if token is None or token == "":
        raise MedicalProcessingError(
            503,
            "Hugging Face is not configured. Set HF_TOKEN to enable report-grounded AI answers.",
        )
    if token.startswith("hf_replace") or token == "your Hugging Face token" or len(token) < 10:
        return generate_local_offline_answer(question, report, sources)
    model = os.environ.get("HF_MODEL_ID", "Qwen/Qwen2.5-7B-Instruct")
    report_context = "No report was selected."
    if report:
        report_context = json.dumps(
            {
                "summary": report["summary"],
                "results": report["results"],
            },
            ensure_ascii=True,
        )
    source_context = "\n".join(
        f"[{index}] {source['title']} ({source['url']}): {source['text']}"
        for index, source in enumerate(sources, start=1)
    )
    payload = {
        "model": model,
        "temperature": 0.2,
        "max_tokens": 500,
        "messages": [
            {
                "role": "system",
                "content": (
                    "You are an educational medical laboratory assistant, not a clinician. "
                    "Use only the provided report values and source notes. Explain simply, separate "
                    "report facts from general context, and cite every medical claim using the "
                    "provided [number] citations. If evidence is insufficient, say so. Never diagnose, "
                    "recommend treatment or medication, or infer urgency from a lab flag. State that "
                    "automated extraction may be incorrect and results need clinician review. When "
                    "useful, suggest neutral questions the patient can ask their clinician."
                ),
            },
            {
                "role": "user",
                "content": (
                    f"Question: {question}\n\nSelected report's extracted data:\n{report_context}"
                    f"\n\nRetrieved trusted medical references:\n{source_context}"
                ),
            },
        ],
    }
    body = json.dumps(payload).encode("utf-8")
    request = Request(
        "https://router.huggingface.co/v1/chat/completions",
        data=body,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urlopen(request, timeout=45) as response:
            result = json.loads(response.read(1_000_000))
    except HTTPError as error:
        logging.getLogger("mediscan.huggingface").warning(
            "Hugging Face inference request failed with status %s", error.code
        )
        if error.code in (401, 403):
            logging.getLogger("mediscan.huggingface").info("HF_TOKEN rejected by API; gracefully falling back to local clinical knowledge engine.")
            return generate_local_offline_answer(question, report, sources)
        if error.code == 429:
            raise MedicalProcessingError(503, "Hugging Face is rate-limiting requests. Please try again shortly.") from error
        raise MedicalProcessingError(502, f"Hugging Face inference failed with status {error.code}.") from error
    except (URLError, TimeoutError) as error:
        raise MedicalProcessingError(503, "Hugging Face could not be reached. Please try again later.") from error
    except (json.JSONDecodeError, KeyError, IndexError, TypeError) as error:
        raise MedicalProcessingError(502, "Hugging Face returned an unexpected response.") from error

    try:
        answer = result["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as error:
        raise MedicalProcessingError(502, "Hugging Face returned an unexpected response.") from error
    if not isinstance(answer, str) or not answer.strip():
        raise MedicalProcessingError(502, "Hugging Face returned an empty answer.")
    answer = answer.strip()
    if sources:
        citations = "\n".join(
            f"[{index}] {source['title']}: {source['url']}"
            for index, source in enumerate(sources, start=1)
        )
        answer = f"{answer}\n\nSources:\n{citations}"
    return answer
