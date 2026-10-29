"""
Parser pour la liste de patients du jour imprimée en PDF depuis Doctolib
(Agenda > Imprimer, fichier echo.pdf dans Téléchargements)

Le texte du PDF est vectorisé (aucun caractère extractible) : on repère la
grille du tableau grâce aux filets, puis chaque cellule est lue par OCR.
"""

import hashlib
import re
from collections import Counter
from datetime import date, datetime
from pathlib import Path
from typing import List, Optional

import pdfplumber
import pytesseract

from doctolib_parser import Patient


DEFAULT_TESSERACT = r"C:\Program Files\Tesseract-OCR\tesseract.exe"
RESOLUTION = 400

MOIS = {
    'janvier': 1, 'fevrier': 2, 'février': 2, 'mars': 3, 'avril': 4, 'mai': 5, 'juin': 6,
    'juillet': 7, 'aout': 8, 'août': 8, 'septembre': 9, 'octobre': 10, 'novembre': 11,
    'decembre': 12, 'décembre': 12,
}


class DoctolibPdfParser:
    """Parse la liste des patients du jour imprimée depuis Doctolib"""

    def __init__(self, pdf_path: str, tesseract_path: str = DEFAULT_TESSERACT):
        self.pdf_path = pdf_path
        if tesseract_path:
            pytesseract.pytesseract.tesseract_cmd = tesseract_path
        self.appointment_date = ''  # YYYYMMDD, lu dans l'en-tête

    def parse(self) -> List[Patient]:
        """Parse le PDF et retourne la liste des patients"""
        patients = []
        with pdfplumber.open(self.pdf_path) as pdf:
            for page in pdf.pages:
                patients.extend(self._parse_page(page))
        return patients

    def _parse_page(self, page) -> List[Patient]:
        # Filets verticaux du tableau : un par colonne et par ligne
        rules = [r for r in page.rects if r['width'] < 2 and 8 < r['height'] < 20]
        xs = sorted(x for x, n in Counter(round(r['x0']) for r in rules).items() if n >= 3)
        rows = sorted({(round(r['top']), round(r['bottom'])) for r in rules})
        if len(xs) < 2 or not rows:
            return []

        img = page.to_image(resolution=RESOLUTION).original
        k = RESOLUTION / 72

        def read_row(top, bottom):
            cells = []
            for x0, x1 in zip(xs, xs[1:]):
                crop = img.crop((int((x0 + 1) * k), int(top * k), int((x1 - 0.5) * k), int(bottom * k)))
                cells.append(pytesseract.image_to_string(crop, lang='eng', config='--psm 7').strip())
            return cells

        table = [read_row(top, bottom) for top, bottom in rows]

        # Ligne d'en-tête : repère les colonnes par leur titre
        columns = {}
        for i, cells in enumerate(table):
            lowered = [c.lower() for c in cells]
            if any('horaire' in c for c in lowered) and any('patient' in c for c in lowered):
                for j, c in enumerate(lowered):
                    if 'horaire' in c:
                        columns['time'] = j
                    elif 'patient' in c:
                        columns['patient'] = j
                    elif 'motif' in c:
                        columns['motif'] = j
                    elif 'naissance' in c:
                        columns['birth'] = j
                # Date du jour dans le bandeau au-dessus de l'en-tête
                if not self.appointment_date:
                    self.appointment_date = self._parse_day(' '.join(sum(table[:i], [])))
                break

        if not {'time', 'patient', 'birth'} <= columns.keys():
            print("Erreur: en-tête du tableau introuvable dans le PDF")
            return []

        if not self.appointment_date:
            self.appointment_date = date.today().strftime('%Y%m%d')

        patients = []
        for cells in table:
            patient = self._parse_row(cells, columns)
            if patient:
                patients.append(patient)
        return patients

    def _parse_day(self, text: str) -> str:
        """« jeudi 29 octobre » -> YYYYMMDD (année la plus proche d'aujourd'hui)"""
        m = re.search(r'(\d{1,2})\s+([a-zéû]+)', text.lower())
        if not m or m.group(2) not in MOIS:
            return ''
        today = date.today()
        day, month = int(m.group(1)), MOIS[m.group(2)]
        candidates = []
        for year in (today.year - 1, today.year, today.year + 1):
            try:
                candidates.append(date(year, month, day))
            except ValueError:
                pass
        if not candidates:
            return ''
        return min(candidates, key=lambda d: abs(d - today)).strftime('%Y%m%d')

    def _parse_row(self, cells: list, columns: dict) -> Optional[Patient]:
        """Parse une ligne du tableau en objet Patient"""
        time_match = re.search(r'(\d{1,2})[:h](\d{2})', cells[columns['time']])
        birth_match = re.search(r'(\d{2})/(\d{2})/(\d{4})', cells[columns['birth']])
        if not time_match or not birth_match:
            return None

        appointment_time = f"{int(time_match.group(1)):02d}{time_match.group(2)}00"
        birth_date = f"{birth_match.group(3)}{birth_match.group(2)}{birth_match.group(1)}"
        procedure = cells[columns['motif']] if 'motif' in columns else 'Echographie'

        # « Mme NOM Prénom », « M. NOM-COMPOSÉ Prénom Second », « NOM Prénom » + icône
        words = cells[columns['patient']].split()
        sex = 'O'
        if words and words[0].rstrip('.') in ('Mme', 'Mlle'):
            sex, words = 'F', words[1:]
        elif words and words[0] in ('M.', 'M'):
            sex, words = 'M', words[1:]
        words = [w for w in words if re.search(r'[A-Za-zÀ-ÿ]{2,}', w)]

        last, first = [], []
        for w in words:
            # Le nom est en majuscules, le prénom suit
            if not first and w == w.upper():
                last.append(w)
            else:
                first.append(w)
        if not last:
            return None
        last_name = ' '.join(last)
        first_name = ' '.join(first)

        # Pas d'identifiant Doctolib dans le PDF : identifiant stable dérivé de l'identité
        identity = f"{last_name}|{first_name.lower()}|{birth_date}"
        patient_id = str(int(hashlib.sha1(identity.encode('utf-8')).hexdigest(), 16))[:10]
        accession_number = str(int(hashlib.sha1(
            f"{identity}|{self.appointment_date}{appointment_time}".encode('utf-8')).hexdigest(), 16))[:10]
        study_uid = (f"1.2.826.0.1.3680043.8.498.{int(patient_id)}"
                     f".{int(self.appointment_date)}.{int(appointment_time)}")

        return Patient(
            patient_id=patient_id,
            last_name=last_name,
            first_name=first_name,
            birth_date=birth_date,
            sex=sex,
            appointment_date=self.appointment_date,
            appointment_time=appointment_time,
            modality='US',  # Ultrasound
            procedure_description=procedure,
            accession_number=accession_number,
            study_instance_uid=study_uid
        )


if __name__ == '__main__':
    # Test du parser
    import sys
    from doctolib_parser import filter_echo_patients

    sys.stdout.reconfigure(encoding='utf-8')
    pdf_path = sys.argv[1] if len(sys.argv) > 1 else str(Path.home() / 'Downloads' / 'echo.pdf')

    parser = DoctolibPdfParser(pdf_path)
    patients = parser.parse()

    print(f"\nDate: {parser.appointment_date} - Total patients: {len(patients)}")
    for p in patients:
        print(f"  {p.appointment_time[:2]}:{p.appointment_time[2:4]} - {p.last_name} {p.first_name} "
              f"[{p.sex}] {p.birth_date} ({p.procedure_description}) id={p.patient_id}")

    echo_patients = filter_echo_patients(patients)
    print(f"\nPatients écho/thyroïde: {len(echo_patients)}")
    for p in echo_patients:
        print(f"  {p.appointment_time[:2]}:{p.appointment_time[2:4]} - {p.last_name} {p.first_name}")
