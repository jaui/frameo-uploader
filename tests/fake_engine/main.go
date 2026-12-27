// Test-Engine: bildet die Ausgaben von "unframeo" nach, damit die Oberfläche
// ohne echten Bilderrahmen getestet werden kann.
//
//	go build -o tests/bin/fake-engine.exe ./tests/fake_engine
//
// Besonderes Verhalten für Tests:
//   - FAKE_ENGINE_DELAY_MS: Dauer je gesendetem Foto (Vorgabe 80)
//   - Dateiname enthält "abgelehnt": der Rahmen lehnt das Foto ab
//   - Dateiname enthält "getrennt":  die Verbindung reißt bei diesem Foto ab
//   - Dateiname enthält "haengt":    das Foto wird nie bestätigt
//   - Dateiname enthält "absturz":   die Engine endet ohne Meldung
package main

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"time"
)

type config struct {
	Name  string `json:"name"`
	Frame string `json:"frame"`
}

func main() {
	args := os.Args[1:]
	configPath := ""
	frame := "Wohnzimmer"
	timeout := 15 * time.Minute
	var rest []string
	for i := 0; i < len(args); i++ {
		a := args[i]
		if a == "-config" && i+1 < len(args) {
			configPath = args[i+1]
			i++
			continue
		}
		if a == "-caption" && i+1 < len(args) {
			i++
			continue
		}
		if a == "-frame" && i+1 < len(args) {
			frame = args[i+1]
			i++
			continue
		}
		if a == "-discover" && i+1 < len(args) {
			i++
			continue
		}
		if a == "-timeout" && i+1 < len(args) {
			var err error
			if timeout, err = time.ParseDuration(args[i+1]); err != nil {
				fail("run \"unframeo\" with no arguments for usage")
			}
			i++
			continue
		}
		if a == "-fit" || a == "-single-segment" || a == "-v" {
			continue
		}
		rest = append(rest, a)
	}
	if len(rest) == 0 || configPath == "" {
		fmt.Fprintln(os.Stderr, "unframeo: no command given")
		os.Exit(1)
	}

	cmd, cmdArgs := rest[0], rest[1:]
	switch cmd {
	case "frames":
		loadOrFail(configPath, true)
		if load(configPath).Frame == "" {
			fmt.Println("No frames are paired yet.")
			return
		}
		fmt.Printf("* %-12s %s  paired %s\n", "Wohnzimmer", "0xabc123", "2026-11-12")
		fmt.Printf("  %-12s %s  paired %s\n", "Küche", "0xdef456", "2026-10-01")
	case "info":
		loadOrFail(configPath, false)
		screen := "1280 by 800"
		if frame == "Küche" {
			screen = "1920 by 1200"
		}
		fmt.Println(frame)
		fmt.Println("  Reached     over local")
		fmt.Printf("  Name        %s\n", frame)
		fmt.Println("  Placement   Regal")
		fmt.Printf("  Screen      %s\n", screen)
		fmt.Println("  May view    true")
		fmt.Println("  May manage  false")
	case "discover":
		fmt.Println("192.168.1.148:42554")
		fmt.Println("  Advertised  b162275641c1dd8612b5f744a5681fbc404c5e23db791f2176da2e0556aad94")
		fmt.Println("  Paired as   Wohnzimmer")
	case "pair":
		if len(cmdArgs) != 1 {
			fmt.Fprintln(os.Stderr, "unframeo: usage: unframeo pair <code>")
			os.Exit(1)
		}
		os.MkdirAll(filepath.Dir(configPath), 0o755)
		// Wie die echte Engine: die Konfiguration entsteht schon vor dem Verbinden,
		// mit PC- und Kontoname als Absender. Der bleibt bei weiteren Kopplungen.
		cfg := load(configPath)
		if cfg.Name == "" {
			host, _ := os.Hostname()
			cfg.Name = host + "\\nutzer@" + host
			save(configPath, cfg)
		}
		if cmdArgs[0] == "00000000" {
			fail("that code was not accepted: check the digits and try again")
		}
		save(configPath, config{Name: cfg.Name, Frame: "Wohnzimmer"})
		fmt.Println("Paired with Wohnzimmer.")
		fmt.Printf("Its address is 0xabc123, saved in %s.\n", configPath)
	case "send":
		loadOrFail(configPath, false)
		if len(cmdArgs) == 0 {
			fmt.Fprintln(os.Stderr, "unframeo: usage: unframeo send <file|url>...")
			os.Exit(1)
		}
		// Erst alle Dateien prüfen, dann verbinden.
		for _, path := range cmdArgs {
			st, err := os.Stat(path)
			if err != nil {
				fail(err.Error())
			}
			if st.Size() == 0 {
				fail(path + " is empty")
			}
		}
		delay := 80
		if ms, err := strconv.Atoi(os.Getenv("FAKE_ENGINE_DELAY_MS")); err == nil {
			delay = ms
		}
		deadline := time.Now().Add(timeout)
		for i, path := range cmdArgs {
			time.Sleep(time.Duration(delay) * time.Millisecond)
			name := filepath.Base(path)
			switch {
			case strings.Contains(name, "abgelehnt"):
				fail("sending " + path + ": frameo: the frame refused the photo: the frame reported a failure without saying what")
			case strings.Contains(name, "getrennt"):
				fail("sending " + path + ": frameo: send MediaDataSegment: sdg: connection closed")
			case strings.Contains(name, "absturz"):
				os.Exit(3)
			case strings.Contains(name, "haengt"):
				time.Sleep(time.Until(deadline))
			}
			if time.Now().After(deadline) {
				fail("sending " + path + ": frameo: waiting for the photo to be accepted: context deadline exceeded")
			}
			fmt.Printf("Sent %s to %s as %d.\n", path, frame, 1000+i)
		}
	case "name":
		loadOrFail(configPath, false)
		cfg := load(configPath)
		if len(cmdArgs) == 0 {
			fmt.Println(cfg.Name)
			return
		}
		cfg.Name = cmdArgs[0]
		save(configPath, cfg)
		fmt.Printf("This client is now %q to every frame, saved in %s.\n", cfg.Name, configPath)
	case "forget":
		loadOrFail(configPath, false)
		// Schlüssel und Absendername bleiben wie bei der echten Engine erhalten.
		save(configPath, config{Name: load(configPath).Name})
		fmt.Printf("Forgot %s. The frame still lists this client until it is removed there too.\n", strings.Join(cmdArgs, " "))
	default:
		fmt.Fprintf(os.Stderr, "unframeo: unknown command %q\n", cmd)
		os.Exit(1)
	}
}

func fail(message string) {
	fmt.Fprintln(os.Stderr, "unframeo: "+message)
	os.Exit(1)
}

func load(path string) config {
	var cfg config
	if blob, err := os.ReadFile(path); err == nil {
		json.Unmarshal(blob, &cfg)
	}
	return cfg
}

func save(path string, cfg config) {
	blob, _ := json.Marshal(cfg)
	os.WriteFile(path, blob, 0o600)
}

func loadOrFail(path string, allowMissing bool) {
	if _, err := os.Stat(path); err == nil {
		return
	}
	if allowMissing {
		fmt.Println("No frames are paired yet.")
		os.Exit(0)
	}
	fmt.Fprintf(os.Stderr, "unframeo: config: no configuration at %s; run \"unframeo pair <code>\" to create one\n", path)
	os.Exit(1)
}
