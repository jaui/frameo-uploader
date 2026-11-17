// Test-Engine: bildet die Ausgaben von "unframeo" nach, damit die Oberfläche
// ohne echten Bilderrahmen getestet werden kann.
//
//	go build -o tests/bin/fake-engine.exe ./tests/fake_engine
package main

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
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
			i++
			continue
		}
		if a == "-discover" && i+1 < len(args) {
			i++
			continue
		}
		if a == "-timeout" && i+1 < len(args) {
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
		fmt.Printf("* %-12s %s  paired %s\n", "Wohnzimmer", "0xabc123", "2026-11-12")
		fmt.Printf("  %-12s %s  paired %s\n", "Küche", "0xdef456", "2026-10-01")
	case "info":
		loadOrFail(configPath, false)
		fmt.Println("Wohnzimmer")
		fmt.Println("  Reached     over local")
		fmt.Println("  Name        Wohnzimmer")
		fmt.Println("  Placement   Regal")
		fmt.Println("  Screen      1280 by 800")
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
		if cmdArgs[0] == "00000000" {
			fmt.Fprintln(os.Stderr, "unframeo: that code was not accepted: check the digits and try again")
			os.Exit(1)
		}
		os.MkdirAll(filepath.Dir(configPath), 0o755)
		blob, _ := json.Marshal(config{Name: "Windows-PC", Frame: "Wohnzimmer"})
		os.WriteFile(configPath, blob, 0o600)
		fmt.Println("Paired with Wohnzimmer.")
		fmt.Printf("Its address is 0xabc123, saved in %s.\n", configPath)
	case "send":
		loadOrFail(configPath, false)
		if len(cmdArgs) == 0 {
			fmt.Fprintln(os.Stderr, "unframeo: usage: unframeo send <file|url>...")
			os.Exit(1)
		}
		for i, path := range cmdArgs {
			if _, err := os.Stat(path); err != nil {
				fmt.Fprintf(os.Stderr, "unframeo: sending %s: file not found\n", filepath.Base(path))
				os.Exit(1)
			}
			time.Sleep(80 * time.Millisecond)
			fmt.Printf("Sent %s to Wohnzimmer as %d.\n", filepath.Base(path), 1000+i)
		}
	case "name":
		loadOrFail(configPath, false)
		fmt.Println("Windows-PC")
	case "forget":
		loadOrFail(configPath, false)
		os.Remove(configPath)
		fmt.Printf("Forgot %s. The frame still lists this client until it is removed there too.\n", strings.Join(cmdArgs, " "))
	default:
		fmt.Fprintf(os.Stderr, "unframeo: unknown command %q\n", cmd)
		os.Exit(1)
	}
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
