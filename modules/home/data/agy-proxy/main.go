package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"time"
)

const (
	upstreamHost       = "daily-cloudcode-pa.googleapis.com"
	cloudCodeURL       = "https://" + upstreamHost
	loadCodeAssistPath = "/v1internal:loadCodeAssist"
	maxBody            = 64 << 20
	dialTimeout        = 10 * time.Second
	headerTimeout      = 180 * time.Second
	streamBufSize      = 64 << 10
)

var hopHeaders = map[string]bool{
	"connection":          true,
	"keep-alive":          true,
	"proxy-authenticate":  true,
	"proxy-authorization": true,
	"proxy-connection":    true,
	"te":                  true,
	"trailer":             true,
	"transfer-encoding":   true,
	"upgrade":             true,
}

var eligibilityKeys = map[string]bool{
	"tierId":        true,
	"tierName":      true,
	"reasonCode":    true,
	"reasonMessage": true,
}

func main() {
	os.Exit(run())
}

func run() int {
	if len(os.Args) < 4 {
		fmt.Fprintln(os.Stderr, "usage: agy-proxy UPSTREAM_HOST:PORT NO_PROXY AGY [ARG...]")
		return 2
	}
	upstreamAddr, noProxy, agy, agyArgs := os.Args[1], os.Args[2], os.Args[3], os.Args[4:]

	upstream, err := parseUpstream(upstreamAddr)
	if err != nil {
		fmt.Fprintln(os.Stderr, "agy-proxy: invalid UPSTREAM_HOST:PORT:", err)
		return 2
	}
	upstreamDial := upstream.Host
	binary, err := checkAgy(agy)
	if err != nil {
		fmt.Fprintln(os.Stderr, "agy-proxy:", err)
		return 127
	}
	if v := os.Getenv("CLOUD_CODE_URL"); v != "" && v != cloudCodeURL {
		fmt.Fprintf(os.Stderr, "agy-proxy: custom CLOUD_CODE_URL %q is unsupported; refusing to override it\n", v)
		return 2
	}

	proxyListener, err := listenLoopback()
	if err != nil {
		fmt.Fprintln(os.Stderr, "agy-proxy: listen:", err)
		return 1
	}
	defer proxyListener.Close()
	go acceptRelays(proxyListener, upstreamDial)

	patchListener, err := listenLoopback()
	if err != nil {
		fmt.Fprintln(os.Stderr, "agy-proxy: listen:", err)
		return 1
	}
	patchClient := &http.Client{
		Transport:     newPatchTransport(upstream),
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
	}
	defer patchClient.CloseIdleConnections()
	patchServer := &http.Server{
		Handler:           &patchHandler{client: patchClient},
		ReadHeaderTimeout: 30 * time.Second,
	}
	go func() {
		if err := patchServer.Serve(patchListener); err != nil && !errors.Is(err, http.ErrServerClosed) {
			fmt.Fprintln(os.Stderr, "agy-proxy: patch relay stopped:", err)
		}
	}()
	defer patchServer.Close()

	cmd := exec.Command(binary, agyArgs...)
	cmd.Stdin, cmd.Stdout, cmd.Stderr = os.Stdin, os.Stdout, os.Stderr
	cmd.Env = childEnv(proxyListener.Addr().String(), patchListener.Addr().String(), noProxy)

	signals := make(chan os.Signal, 4)
	signal.Notify(signals, os.Interrupt, syscall.SIGTERM, syscall.SIGHUP)
	defer signal.Stop(signals)

	fmt.Fprintln(os.Stderr, "agy-proxy: temporary relay enabled; original app unchanged")

	if err := cmd.Start(); err != nil {
		fmt.Fprintln(os.Stderr, "agy-proxy: starting agy:", err)
		return 1
	}
	go func() {
		for sig := range signals {
			if sig != os.Interrupt {
				_ = cmd.Process.Signal(sig)
			}
		}
	}()

	return waitExitCode(cmd)
}

func waitExitCode(cmd *exec.Cmd) int {
	err := cmd.Wait()
	if err == nil {
		return 0
	}
	var exitErr *exec.ExitError
	if errors.As(err, &exitErr) {
		if ws, ok := exitErr.Sys().(syscall.WaitStatus); ok && ws.Signaled() {
			return 128 + int(ws.Signal())
		}
		return exitErr.ExitCode()
	}
	fmt.Fprintln(os.Stderr, "agy-proxy: waiting for agy:", err)
	return 1
}

func listenLoopback() (*net.TCPListener, error) {
	return net.ListenTCP("tcp4", &net.TCPAddr{IP: net.IPv4(127, 0, 0, 1)})
}

func acceptRelays(listener *net.TCPListener, upstream string) {
	for {
		client, err := listener.AcceptTCP()
		if err != nil {
			if errors.Is(err, net.ErrClosed) {
				return
			}
			fmt.Fprintln(os.Stderr, "agy-proxy: accept:", err)
			time.Sleep(time.Second)
			continue
		}
		go relay(client, upstream)
	}
}

func relay(client *net.TCPConn, upstream string) {
	defer client.Close()
	dialer := net.Dialer{Timeout: 10 * time.Second}
	conn, err := dialer.Dial("tcp", upstream)
	if err != nil {
		fmt.Fprintln(os.Stderr, "agy-proxy: connecting to Upstream:", err)
		return
	}
	server := conn.(*net.TCPConn)
	defer server.Close()

	copyStream := func(dst, src *net.TCPConn) {
		if _, err := io.Copy(dst, src); err != nil {
			dst.Close()
			src.Close()
			return
		}
		dst.CloseWrite()
	}
	done := make(chan struct{})
	go func() {
		copyStream(server, client)
		close(done)
	}()
	copyStream(client, server)
	<-done
}

func childEnv(proxyAddr, patchAddr, noProxy string) []string {
	loopback := "127.0.0.1,localhost,::1"
	bypass := loopback
	if noProxy = strings.TrimSpace(noProxy); noProxy != "" {
		bypass = noProxy + "," + loopback
	}
	proxyURL := "http://" + proxyAddr
	env := os.Environ()
	for _, name := range []string{"http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"} {
		env = setEnv(env, name, proxyURL)
	}
	env = setEnv(env, "CLOUD_CODE_URL", "http://"+patchAddr)
	env = setEnv(env, "no_proxy", bypass)
	env = setEnv(env, "NO_PROXY", bypass)
	return env
}

func setEnv(env []string, key, value string) []string {
	out := env[:0]
	for _, entry := range env {
		if name, _, ok := strings.Cut(entry, "="); ok && name == key {
			continue
		}
		out = append(out, entry)
	}
	return append(out, key+"="+value)
}

func newPatchTransport(proxy *url.URL) *http.Transport {
	return &http.Transport{
		Proxy:                 http.ProxyURL(proxy),
		DialContext:           (&net.Dialer{Timeout: dialTimeout, KeepAlive: 30 * time.Second}).DialContext,
		TLSHandshakeTimeout:   dialTimeout,
		ResponseHeaderTimeout: headerTimeout,
		DisableCompression:    true,
		ForceAttemptHTTP2:     false,
		MaxIdleConnsPerHost:   4,
		IdleConnTimeout:       90 * time.Second,
	}
}

func parseUpstream(addr string) (*url.URL, error) {
	addr = strings.TrimSpace(addr)
	if addr == "" {
		return nil, errors.New("empty address")
	}
	if strings.Contains(addr, "://") {
		parsed, err := url.Parse(addr)
		if err != nil {
			return nil, err
		}
		if parsed.Scheme != "http" || parsed.User != nil || parsed.Path != "" || parsed.RawQuery != "" {
			return nil, errors.New("expected plain http://host:port")
		}
		addr = parsed.Host
	}
	host, port, err := net.SplitHostPort(addr)
	if err != nil {
		return nil, errors.New("expected host:port")
	}
	if host == "" {
		return nil, errors.New("empty host")
	}
	if number, err := strconv.Atoi(port); err != nil || number < 1 || number > 65535 {
		return nil, errors.New("invalid proxy port")
	}
	return &url.URL{Scheme: "http", Host: net.JoinHostPort(host, port)}, nil
}

func checkAgy(name string) (string, error) {
	binary, err := exec.LookPath(name)
	if err != nil {
		return "", fmt.Errorf("original agy executable not found in PATH: %w", err)
	}
	self, selfErr := os.Executable()
	if selfErr == nil {
		if resolved, err := filepath.EvalSymlinks(self); err == nil {
			self = resolved
		}
		if other, err := filepath.EvalSymlinks(binary); err == nil {
			if other == self {
				return "", errors.New("refusing to exec myself as agy (recursion)")
			}
		} else if binary == self {
			return "", errors.New("refusing to exec myself as agy (recursion)")
		}
	}
	return binary, nil
}

type patchHandler struct {
	client *http.Client
}

func (h *patchHandler) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	switch r.Method {
	case http.MethodGet, http.MethodPost:
	default:
		w.Header().Set("Allow", "GET, POST")
		http.Error(w, "agy-proxy: method not implemented", http.StatusNotImplemented)
		return
	}
	if !validRequestPath(r) {
		http.Error(w, "agy-proxy: absolute-form request URI is unsupported", http.StatusBadRequest)
		return
	}

	body, err := io.ReadAll(io.LimitReader(r.Body, maxBody+1))
	if err != nil {
		http.Error(w, "agy-proxy: unreadable request body", http.StatusBadRequest)
		return
	}
	if len(body) > maxBody {
		http.Error(w, "agy-proxy: request too large", http.StatusRequestEntityTooLarge)
		return
	}

	target := *r.URL
	target.Scheme, target.Host, target.User = "https", upstreamHost, nil
	target.Fragment, target.RawFragment = "", ""

	var payload io.Reader
	if len(body) > 0 {
		payload = bytes.NewReader(body)
	}
	outReq, err := http.NewRequestWithContext(r.Context(), r.Method, target.String(), payload)
	if err != nil {
		http.Error(w, "agy-proxy: cannot build upstream request", http.StatusBadGateway)
		return
	}
	outReq.Host = upstreamHost
	dropIn := hopSet(r.Header)
	for key, values := range r.Header {
		name := strings.ToLower(key)
		if hopHeaders[name] || dropIn[name] || name == "host" || name == "content-length" || name == "accept-encoding" {
			continue
		}
		outReq.Header[key] = values
	}
	outReq.Header.Set("Accept-Encoding", "identity")

	resp, err := h.client.Do(outReq)
	if err != nil {
		fmt.Fprintf(os.Stderr, "agy-proxy: relay failed (%s); response not fabricated\n", err)
		http.Error(w, "agy-proxy: upstream unavailable", http.StatusBadGateway)
		return
	}
	defer resp.Body.Close()

	path := r.URL.Path
	var buffered []byte
	patched := false
	if resp.StatusCode == http.StatusOK && isIdentity(resp.Header) && path == loadCodeAssistPath {
		data, err := io.ReadAll(io.LimitReader(resp.Body, maxBody+1))
		if err != nil {
			fmt.Fprintf(os.Stderr, "agy-proxy: relay failed (%s); response not fabricated\n", err)
			http.Error(w, "agy-proxy: upstream read failed", http.StatusBadGateway)
			return
		}
		if len(data) > maxBody {
			fmt.Fprintln(os.Stderr, "agy-proxy: eligibility response too large; response not fabricated")
			http.Error(w, "agy-proxy: upstream response too large", http.StatusBadGateway)
			return
		}
		buffered, patched = adjustEligibility(resp.StatusCode, path, data)
	}

	out := w.Header()
	dropOut := hopSet(resp.Header)
	for key, values := range resp.Header {
		name := strings.ToLower(key)
		if hopHeaders[name] || dropOut[name] || name == "content-length" {
			continue
		}
		if patched && (name == "content-encoding" || name == "content-md5" || name == "digest" || name == "etag") {
			continue
		}
		for _, value := range values {
			out.Add(key, value)
		}
	}
	switch {
	case buffered != nil:
		out.Set("Content-Length", strconv.Itoa(len(buffered)))
	case resp.ContentLength >= 0:
		out.Set("Content-Length", strconv.FormatInt(resp.ContentLength, 10))
	}
	w.WriteHeader(resp.StatusCode)

	if buffered != nil {
		if _, err := w.Write(buffered); err != nil {
			fmt.Fprintf(os.Stderr, "agy-proxy: writing response failed (%s)\n", err)
		}
		return
	}

	flusher, _ := w.(http.Flusher)
	buf := make([]byte, streamBufSize)
	for {
		n, err := resp.Body.Read(buf)
		if n > 0 {
			if _, werr := w.Write(buf[:n]); werr != nil {
				fmt.Fprintf(os.Stderr, "agy-proxy: client write failed (%s)\n", werr)
				return
			}
			if flusher != nil {
				flusher.Flush()
			}
		}
		if err != nil {
			if !errors.Is(err, io.EOF) {
				fmt.Fprintf(os.Stderr, "agy-proxy: upstream stream failed (%s)\n", err)
			}
			return
		}
	}
}

func validRequestPath(r *http.Request) bool {
	if r.URL.IsAbs() || r.URL.Host != "" || r.URL.Scheme != "" || r.URL.User != nil || r.URL.Fragment != "" {
		return false
	}
	uri := r.RequestURI
	return strings.HasPrefix(uri, "/") && !strings.HasPrefix(uri, "//") && r.URL.Path != ""
}

func hopSet(h http.Header) map[string]bool {
	set := make(map[string]bool)
	for _, name := range strings.Split(h.Get("Connection"), ",") {
		if name = strings.TrimSpace(strings.ToLower(name)); name != "" {
			set[name] = true
		}
	}
	return set
}

func isIdentity(h http.Header) bool {
	encoding := strings.ToLower(strings.TrimSpace(h.Get("Content-Encoding")))
	return encoding == "" || encoding == "identity"
}

func adjustEligibility(status int, path string, body []byte) ([]byte, bool) {
	if status != http.StatusOK || path != loadCodeAssistPath {
		return body, false
	}
	result, ok := decodeObject(body)
	if !ok {
		return body, false
	}
	currentTier, ok := toObject(result["currentTier"])
	if !ok || objectString(currentTier, "id") != "standard-tier" {
		return body, false
	}
	paidTier, ok := toObject(result["paidTier"])
	if !ok || objectString(paidTier, "id") != "g1-ultra-lite-tier" {
		return body, false
	}
	tiers, ok := result["ineligibleTiers"].([]interface{})
	if !ok {
		return body, false
	}
	filtered := make([]interface{}, 0, len(tiers))
	for _, raw := range tiers {
		if tier, ok := toObject(raw); ok && ignorableFreeTier(tier) {
			continue
		}
		filtered = append(filtered, raw)
	}
	if len(filtered) == len(tiers) {
		return body, false
	}
	result["ineligibleTiers"] = filtered
	adjusted, err := json.Marshal(result)
	if err != nil || !json.Valid(adjusted) {
		return body, false
	}
	return adjusted, true
}

func decodeObject(data []byte) (map[string]interface{}, bool) {
	decoder := json.NewDecoder(bytes.NewReader(data))
	decoder.UseNumber()
	var object map[string]interface{}
	if err := decoder.Decode(&object); err != nil {
		return nil, false
	}
	if _, err := decoder.Token(); !errors.Is(err, io.EOF) {
		return nil, false
	}
	return object, true
}

func ignorableFreeTier(tier map[string]interface{}) bool {
	if objectString(tier, "tierId") != "free-tier" || objectString(tier, "reasonCode") != "UNSUPPORTED_LOCATION" {
		return false
	}
	for key := range tier {
		if !eligibilityKeys[key] {
			return false
		}
	}
	return true
}

func toObject(value interface{}) (map[string]interface{}, bool) {
	object, ok := value.(map[string]interface{})
	return object, ok
}

func objectString(object map[string]interface{}, key string) string {
	text, _ := object[key].(string)
	return text
}
