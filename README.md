# Your Air at Home · serwer EcoLife ECL01

[English](README.en.md) · [Setup guide](https://pawelfaron.github.io/your-air-at-home/en/help.html)

Odbieraj pomiary z czujników EcoLife AirSensor na własnym komputerze. Historia pozostaje w SQLite. Panel działa w przeglądarce, również bez aplikacji na iPhone’a. Wykresy korzystają z lokalnej kopii Chart.js. Serwer nie potrzebuje konta producenta.

**[Instalacja krok po kroku](https://pawelfaron.github.io/your-air-at-home/pomoc.html#instalacja)** · [Strona aplikacji](https://pawelfaron.github.io/your-air-at-home/) · [Prywatność](https://pawelfaron.github.io/your-air-at-home/prywatnosc.html)

## Uruchomienie na Ubuntu 24.04

Użyj zwykłego konta z sudo. Zarezerwuj adres IPv4 komputera w routerze. Przy pierwszej instalacji pozostaw wolny katalog ~/ecolife. Skrypt tworzy środowisko Pythona i usługi systemd. Wymaga dostępu do internetu podczas instalacji.

```bash
sudo apt update
sudo apt install -y git python3-venv curl openssh-server
cd ~
git clone https://github.com/PawelFaron/your-air-at-home.git
cd your-air-at-home
ECO_DIR="$HOME/ecolife" bash deploy/install.sh
systemctl is-active eco-server eco-dashboard
curl -f http://localhost:8080/api/latest
hostname -I
```

Pusta lista oznacza, że panel czeka na dane. Otwórz http://IP:8080 w domowej sieci. Wstaw własny adres zamiast IP. W aplikacji na iPhonie wybierz „Połącz z serwerem” i wpisz ten sam adres.

**Ogranicz dostęp do zaufanej sieci.** Domyślny panel HTTP słucha na wszystkich interfejsach i nie wymaga logowania. Osoby z dostępem mogą czytać pomiary, zmieniać nazwy i sterować diodami LED. Nie wystawiaj tych usług do internetu. Poza domem możesz użyć VPN lub [osobnego API z logowaniem przez HTTPS i Tailscale Funnel](https://pawelfaron.github.io/your-air-at-home/pomoc.html#remote). API nasłuchuje tylko na 127.0.0.1:8081. Po jego uruchomieniu możesz wyłączyć panel.

| Usługa | Port | Dostęp |
| --- | --- | --- |
| eco-server | 58300 TCP i UDP | Czujniki |
| eco-dashboard | 8080 TCP | Telefon i przeglądarka |
| SSH | 22 TCP | Administrator |
| eco-homekit (opcjonalnie) | 51826 TCP i mDNS | Apple Dom |

## Parowanie

Na Macu z Pythonem 3 użyj [instrukcji parowania](docs/pomoc.html) lub jej [wersji na stronie](https://pawelfaron.github.io/your-air-at-home/pomoc.html). Przygotuj osobne Wi-Fi 2,4 GHz dla urządzeń domowych z dostępem do serwera. Podczas konfiguracji Mac przełącza się na sieć czujnika bez internetu. ECL01 korzysta ze starszego protokołu z fabrycznie ustalonymi parametrami konfiguracji. Paruj w zaufanym otoczeniu. Nie używaj hasła z innych usług.

Przed każdym parowaniem pobierz z serwera aktualny plik `~/ecolife/devices.json`. Zapisz kopię w głównym katalogu projektu na Macu. Wypełnij `provision/config.json` na podstawie przykładu. Wpisz prywatny adres IPv4 serwera bez protokołu i portu. Po zainstalowaniu zależności z `provision/requirements.txt` uruchom polecenie.

```bash
.venv/bin/python provision/auto_provision.py --name "Salon"
```

Przytrzymaj palec na górze ECL01 do białego światła. Po komunikacie DONE prześlij listę na serwer i zrestartuj eco-server zgodnie z instrukcją. Ponowne sparowanie tego samego UUID zastępuje jego wpis. Nie udostępniaj plików config.json, devices.json, bazy, danych mostka ani ich kopii. Usuń zbędne lokalne kopie po uruchomieniu.

## Apple Dom

Po pierwszym pomiarze uruchom opcjonalny mostek. W aplikacji Dom dodaj akcesorium i wpisz kod ręcznie.

```bash
sudo systemctl enable --now eco-homekit
cat ~/ecolife/homekit.pin
```

Po każdym dodaniu czujnika lub zmianie nazwy zrestartuj mostek poleceniem `sudo systemctl restart eco-homekit`. Zabezpiecz pliki homekit.pin i homekit.state.

## Aktualizacja i diagnostyka

Przed aktualizacją wykonaj prywatną kopię katalogu roboczego po zatrzymaniu usług lub użyj mechanizmu kopii SQLite. W katalogu źródeł wykonaj `git pull --ff-only` i ponownie uruchom instalator z tym samym ECO_DIR. Instalator zachowuje bazę i listę czujników. Monitoruj wolne miejsce. Historia jest przechowywana bez limitu czasu.

```bash
curl -f http://localhost:8080/api/health
journalctl -u eco-server -u eco-dashboard -n 40
```

## Testy

Po instalacji przejdź do katalogu źródeł i uruchom `~/ecolife/venv/bin/python -m pip install httpx && ~/ecolife/venv/bin/python -m unittest discover -s tests -v`. Testy tworzą tymczasową bazę i listę czujników. Można je wykonać bez sprzętu.

## Projekt

Niezależna integracja z EcoLife AirSensor ECL01. Repozytorium zawiera serwer, narzędzie konfiguracji na macOS i witrynę GitHub Pages z katalogu docs. Pomiary mają charakter informacyjny. Projekt nie jest powiązany z producentem czujników.

Pomoc techniczna [ecolifesupport@pisz.to](mailto:ecolifesupport@pisz.to).

Chart.js 4.4.1 jest dostępny na [licencji MIT](server/web/Chart-LICENSE.md). Fonty [Manrope](docs/assets/Manrope-OFL.txt) i [Fraunces](docs/assets/Fraunces-OFL.txt) są na licencji SIL OFL. Zdjęcia na [licencji Unsplash](https://unsplash.com/license) przedstawiają [dolinę](https://images.unsplash.com/photo-1470071459604-3b5ec3a7fe05), [salon](https://images.unsplash.com/photo-1600210492486-724fe5c67fb0), [dom](https://images.unsplash.com/photo-1600585154340-be6161a56a0c) i [las](https://images.unsplash.com/photo-1441974231531-c6227db76b6e).

## Podświetlenie ECL01

Serwer obsługuje ustawienia LED dla przygotowywanej wersji 1.1 aplikacji. Zaktualizuj cały serwer wraz z usługą eco-server. Nie trzeba ponownie parować urządzeń. Podczas testu z iPhone’em czujnik ECL01 potwierdził kolejno 0%, 10% i 20% jasności. Harmonogram sprawdzono tylko w symulacji.

- `GET /api/led?uuid=…` zwraca jasność zgłoszoną przez czujnik w polu `reported`, wiek odczytu w sekundach w `age` i stan polecenia w `stage`.
- `POST /api/led` przyjmuje JSON z polami `uuid` i `brightness` od 0 do 100 co 10. Zero wyłącza diody. Opcjonalne pola `start` i `end` to pełne godziny w jednej dobie. Zakres 0–24 oznacza całą dobę. Bez godzin serwer zachowuje dotychczasowe ustawienia.
- Kolejne zgłoszenie TCP odbiera polecenie. Po trzech minutach wygasa ono bez dalszych prób. Stan `confirmed` potwierdza jedynie odczyt jasności. Czujnik nie raportuje godzin.

Opis poleceń pochodzi z projektu [EcoLife Local](https://github.com/szupi-ipuzs/ecolife_ha_local).

## Historia pomiarów

Serwer nie usuwa starych pomiarów. Regularnie rób kopie bazy i sprawdzaj wolne miejsce. W przygotowywanej wersji 1.1 aplikacji możesz przeglądać 1 dzień, 7 dni, 30 dni lub własny zakres dat. Zaktualizuj cały serwer zgodnie z instrukcją powyżej.

- `GET /api/range?uuid=…` zwraca pierwszy i ostatni dostępny znacznik czasu w sekundach uniksowych w polach `first` i `last`. Pomija daty sprzed synchronizacji zegara czujnika w 1970 roku.
- `GET /api/series?uuid=…&metric=temp&start=…&end=…` zwraca pary czasu i wartości. Parametry start i end to sekundy uniksowe. Początek należy do zakresu, koniec jest wyłączny. Pojedyncze żądanie obejmuje najwyżej 32 doby. Aplikacja pobiera kolejne części bez utraty próbek. Dostępne parametry to `temp`, `humidity`, `pm25`, `pm10`, `voc` i `pressure`.

## Bezstratna kompresja historii

Po aktualizacji całego serwera instalator włącza timer `eco-archive.timer`. Co sześć godzin serwer kompresuje pomiary i statusy starsze niż 24 godziny. Ostatni odczyt każdego czujnika pozostaje pod ręką także wtedy, gdy urządzenie jest offline. Wszystkie dane zostają w pliku `eco.db`. Serwer nie usuwa pomiarów ze względu na ich wiek.

Archiwum dzieli dane na tygodnie UTC dla każdego czujnika. Używa Zstandard na poziomie 22. Przed zastąpieniem wierszy serwer rozpakowuje blok i porównuje wszystkie wartości. Zapis bloku i usunięcie jego nieskompresowanych wierszy odbywają się w jednej transakcji. Wykres pobiera dane tylko dla potrzebnych tygodni. Duże odpowiedzi HTTP są dodatkowo kompresowane gzip, jeśli klient to obsługuje.

Przed pierwszą kompresją zrób kopię mechanizmem SQLite. Nie kopiuj samego pliku bazy podczas pracy serwera z włączonym WAL. Po pierwszym dużym pakowaniu serwer odzyska wolne miejsce przez VACUUM, jeśli ponad połowa stron bazy jest pusta. W trakcie tej operacji SQLite może potrzebować dodatkowego miejsca i na chwilę wstrzymać zapis.

Sprawdzenie harmonogramu, ręczne uruchomienie i kontrola archiwum na standardowej instalacji systemowej.

```bash
systemctl list-timers eco-archive.timer
sudo systemctl start eco-archive.service
cd ~/ecolife
venv/bin/python eco_archive.py verify
```

Do pełnego eksportu SQL użyj osobnej kopii. Zapytanie bezpośrednio do tabeli `measurements` nie obejmuje skompresowanych wierszy. Poniższe polecenia tworzą prywatny katalog, zapisują spójną kopię i odtwarzają w niej oryginalne tabele. Zadbaj o wolne miejsce na rozpakowane dane.

```bash
cd ~/ecolife
umask 077
export_dir=$(mktemp -d "$HOME/ecolife-export.XXXXXXXX")
venv/bin/python -c 'import sqlite3, sys; sqlite3.connect("file:eco.db?mode=ro", uri=True).backup(sqlite3.connect(sys.argv[1]))' "$export_dir/eco.db"
venv/bin/python eco_archive.py unpack --db "$export_dir/eco.db"
```

Przechowuj kopie poza publicznym repozytorium. Starsze wersje serwera nie odczytają skompresowanych bloków.
