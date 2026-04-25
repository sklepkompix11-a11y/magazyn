# Magazyn i Allegro

Prosty lokalny program z dwoma oddzielnymi obszarami:

- `Magazyn` - lokalna kartoteka produktów po `EAN`, `nazwa`, `ilość`.
- `Allegro` - import aukcji i zmiana liczby sztuk wystawionej na Allegro.

## Uruchomienie

```powershell
python .\server.py
```

Potem otwórz:

```text
http://127.0.0.1:8765
```

## Logowanie do programu

Przy pierwszym uruchomieniu program pokaże ekran utworzenia konta administratora. Ustaw login i hasło, a potem używaj go do wejścia do programu.

Zabezpieczenia:

- hasło jest zapisywane jako hash PBKDF2 z losową solą, nie jako tekst,
- API magazynu i Allegro wymaga aktywnej sesji,
- sesja jest trzymana w ciasteczku `HttpOnly` z `SameSite=Strict`,
- po kilku błędnych próbach logowania backend czasowo blokuje kolejne próby.

Dane logowania i sesji zapisują się w:

```text
data/auth.json
data/sessions.json
```

### Czyszczenie danych testowych

W zakładce `Połączenie` jest panel `Tryb testowy`. Możesz wyczyścić wybrane dane:

- magazyn, przyjęcia i historię ruchów,
- zamówienia online,
- cache stanów Allegro,
- token Allegro.

Program wymaga wpisania `WYCZYSC` i dodatkowego potwierdzenia w przeglądarce. Konto administratora i konfiguracja aplikacji Allegro nie są usuwane.

## Magazyn

Zakładka `Magazyn` działa lokalnie, bez logowania do Allegro.

Dane zapisują się w:

```text
data/warehouse.json
```

### Przyjęcie towaru

W zakładce `Magazyn` kliknij `Przyjmij towar`. Otworzy się osobny ekran przyjęcia dostawy:

1. Wpisz albo zeskanuj `EAN`.
2. Wpisz `ilość`.
3. Kliknij `Dodaj`.
4. Powtarzaj dla kolejnych towarów.
5. Kliknij `Zaakceptuj przyjęcie`, żeby zwiększyć stany magazynowe.

Jeśli EAN jest nowy, podaj też nazwę produktu. Jeśli EAN istnieje już w magazynie, nazwa uzupełni się automatycznie w buforze.

Historia ostatnich przyjęć zapisuje się w:

```text
data/receipts.json
```

### Kartoteka produktu

W magazynie kliknij `Kartoteka` przy produkcie albo zeskanuj EAN w polu `skanuj EAN i Enter`.

Kartoteka pokazuje:

- EAN,
- nazwę,
- aktualny stan magazynu,
- stan powiązanej oferty Allegro,
- wolne sztuki,
- historię ruchów magazynowych.

Przy produkcie możesz zapisać `ID oferty Allegro`. Powiązanie jest trzymane przy EAN, czyli jeden produkt magazynowy może mieć jedną powiązaną ofertę Allegro.

### Ruchy magazynowe

Program zapisuje ruchy:

- `PRZYJĘCIE` - po zaakceptowaniu przyjęcia towaru,
- `WYDANIE` - po wydaniu towaru z kartoteki produktu,
- `KOREKTA` - po ręcznej zmianie ilości.

Historia ruchów zapisuje się w:

```text
data/movements.json
```

CSV magazynu:

```csv
ean,name,quantity
5901234567890,Kabel USB-C 1m,50
5900000000001,Zasilacz 12V,20
```

## Zamówienia online

Zakładka `Zamówienia` służy do kontroli zakupów u dostawców i w sklepach internetowych.

Typowy obieg:

1. Wpisujesz numer zamówienia, sklep/dostawcę, wartość i planowaną dostawę.
2. Dodajesz pozycje: `EAN`, `nazwa`, `ilość`, opcjonalnie `cena/szt.`.
3. Gdy paczka przyjdzie, otwierasz `Szczegóły`.
4. Przy każdej pozycji wpisujesz ile sztuk faktycznie przyszło.
5. Klikasz `Przyjmij zaznaczone do magazynu`.

Program automatycznie zwiększa stan magazynowy odebranych produktów, zapisuje ruch `PRZYJĘCIE`, aktualizuje status zamówienia i pokazuje ile sztuk jeszcze brakuje.

Zamówienia zapisują się w:

```text
data/orders.json
```

## Allegro

Zakładka `Allegro` służy tylko do aukcji Allegro:

- import aukcji przez `GET /sale/offers`,
- zmiana stanu aukcji przez `PUT /sale/offer-quantity-change-commands/{commandId}`,
- autoaktualizacja widoku po zdarzeniach `OFFER_STOCK_CHANGED`.

Po zalogowaniu do Allegro program sprawdza zmiany stanów w tle co około 60 sekund. Działa to również po stronie backendu, więc nie trzeba ręcznie klikać `Włącz autoaktualizację`, gdy serwer programu jest uruchomiony.

### Zamówienia Allegro

W zakładce `Allegro` możesz pobrać zamówienia sprzedażowe z Allegro. Program pokazuje status, pozycje, ilości oraz dopasowanie pozycji do magazynu po EAN. Dzięki temu widać, czy po realizacji zamówienia zostanie stan na magazynie.

### Etykiety wysyłkowe Allegro

W zakładce `Allegro` uzupełnij `Ustawienia etykiet`: dane nadawcy i domyślne wymiary paczki. Potem przy pojedynczym zamówieniu kliknij `Generuj`, żeby utworzyć przesyłkę w Wysyłam z Allegro i pobrać etykietę PDF. Pliki zapisują się lokalnie w:

```text
data/labels/
```

Do pobierania zamówień potrzebny jest scope:

```text
allegro:api:orders:read
allegro:api:shipments:read
allegro:api:shipments:write
```

Po aktualizacji programu zaloguj Allegro ponownie, żeby nowy token miał to uprawnienie.

Do Allegro potrzebujesz aplikacji typu Device:

1. Wejdź do panelu aplikacji Allegro:
   - produkcja: https://apps.developer.allegro.pl/
   - sandbox: https://apps.developer.allegro.pl.allegrosandbox.pl/
2. Utwórz aplikację typu Device.
3. W programie wklej `Client ID` i `Client Secret`.
4. Kliknij `Zaloguj przez Allegro`.

Program prosi o scope:

```text
allegro:api:sale:offers:read allegro:api:sale:offers:write
```

## Dane lokalne

- `data/config.json` - Client ID, Client Secret i środowisko.
- `data/tokens.json` - tokeny OAuth Allegro.
- `data/warehouse.json` - lokalny magazyn po EAN.
- `data/receipts.json` - historia przyjęć towaru.
- `data/movements.json` - historia ruchów magazynowych.
- `data/orders.json` - zamówienia online i kontrola dostaw.
- `data/auth.json` - konto administratora programu.
- `data/sessions.json` - aktywne sesje programu.
- `data/inventory.json` - pomocniczy cache stanów Allegro z poprzednich wersji programu.

Nie udostępniaj plików z katalogu `data/`.
