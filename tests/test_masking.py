"""Address, number and short-name masking; synthetic values only."""
import random
import time
import unittest

import bridge as b


def profile(*values):
    return {'people':[{'values':list(values)}]}


class MaskingTests(unittest.TestCase):
    def mask(self,text,*values):return b.redact(text,profile(*values))[0]

    def test_common_german_details_are_masked_without_a_profile_entry(self):
        for value in ('Lange Straße 12','LANGE STRASSE 12','Am Alten Markt 5','Unter den Linden 12 a','An der Alten Mühle 7',
                      'Berliner Str. 4-6','Neuer Weg 5b','10115 Berlin','D-10115 Berlin','60311 Frankfurt am Main','61348 Bad Homburg',
                      '0300 123456','0300/123456','(0300) 12 34 56','0171-1234567','geb. am 01.02.1980','geboren am 1. Februar 1980',
                      'Kundennr.: 12345','Kunden-Nr. AB-1234567','Vertragsnummer: 12345','IdNr. 12 345 678 901','Steuer-Nr. 123/456/7890'):
            with self.subTest(value=value):self.assertEqual(self.mask(value),'[PRIVATE]')

    def test_complete_address_line_leaves_nothing_behind(self):
        self.assertEqual(self.mask('Am Alten Markt 5, 10115 Berlin'),'[PRIVATE], [PRIVATE]')
        self.assertEqual(self.mask('Firma\nLange Straße 12\n10115 Berlin\nRechnung'),'Firma\n[PRIVATE]\n[PRIVATE]\nRechnung')

    def test_amounts_dates_and_ordinary_text_stay_readable(self):
        for value in ('Im Januar 2024','Am Montag 12.02.2024','Zum Preis von 50 Euro','Verbrauch 12345 kWh','12500 Euro','15000 EUR',
                      'Datum 07.11.2026','2026-11-07','Summe 11,000.00','Rechnung Nr. 4711','Zahlbar bis 01.12.2026','Seite 1 von 2',
                      'Gebühr 12.50','Kundennummer'):
            with self.subTest(value=value):self.assertEqual(self.mask(value),value)
        self.assertEqual(self.mask('Kundennr. 12345 01.02.2024'),'[PRIVATE] 01.02.2024')

    def test_short_names_keep_ordinary_words_but_stay_masked(self):
        self.assertEqual(self.mask('Minute, heutiger Tarif, Route','Ute'),'Minute, heutiger Tarif, Route')
        for text in ('Ute','UTE','ute','Utes Vertrag',"Ute's",'Ute42','_Ute_','FrauUte','UteMustermann','(Ute)'):
            with self.subTest(text=text):self.assertNotIn('ute',self.mask(text,'Ute').lower())

    def test_longer_values_still_match_inside_joined_words(self):
        self.assertEqual(self.mask('HerrBeispielmann Beispielmanns','Beispielmann'),'Herr[PRIVATE] [PRIVATE]s')
        self.assertEqual(self.mask('UteBeispielmann','Ute Beispielmann','Ute'),'[PRIVATE]')

    def test_masking_twice_changes_nothing(self):
        # Sending refuses any text that masking would still change.
        parts=['Lange Straße 12','Am Alten Markt 5','10115 Berlin','0300 123456','+49 300 123456','Tel. 0300 123456','Kundennr.: 12345',
               'Kunden-Nr. AB-1234567','Kundennummer: 7','IBAN','DE12 3456 7890 1234 5678 90','geb. am 01.02.1980','Ute','Rechnung','12,50',
               '01.02.2024','12345678','a@example.org',',',':','\n','Nr.','Bad','Straße','5','Am','[PRIVATE]','Weg 3']
        source=random.Random(12)
        for _ in range(4000):
            text=source.choice((' ','','\n')).join(source.choices(parts,k=source.randint(1,8)))
            once=self.mask(text,'Ute')
            if once:self.assertEqual(self.mask(once,'Ute'),once,repr(text))

    def test_long_words_cannot_stall_the_bridge(self):
        started=time.monotonic()
        for text in ('a'*50000,'1'*50000,'A '*25000,'0300 '*10000,'Am '*16000,'a.'*25000):self.mask(text,'Ute')
        self.assertLess(time.monotonic()-started,5)


if __name__=='__main__':unittest.main()
