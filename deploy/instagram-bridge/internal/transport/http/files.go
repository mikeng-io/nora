package httptransport

// The files in the bridge's custody as the contract's blobs: what people sent, under the bridge's own
// key, and what Nora is about to send, under a key of hers. A key names one file for good.

import (
	"bytes"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"errors"
	"log/slog"
	"net/http"
	"regexp"
	"strconv"
	"strings"
	"time"

	"instagram-bridge/internal/bridge"
)

// fileReadTimeout is how long one file may take to arrive.
const fileReadTimeout = 60 * time.Second

// Whoever reads a file tells what it is from its bytes.
const fileMediaType = "application/octet-stream"

type fileItem struct {
	Key       string `json:"key"`
	Hash      string `json:"hash"`
	MediaType string `json:"media_type"`
	Size      int64  `json:"size"`
	Width     *int   `json:"width"`
	Height    *int   `json:"height"`
}

// held is a file as it was taken in; one whose bytes are no longer those is not told of as absent.
func (p *Part) held(key string) ([]byte, string) {
	record, data, ok := p.Custody.Get(key)
	if !ok {
		return nil, outcomeNothing
	}
	if sum := sha256.Sum256(data); hex.EncodeToString(sum[:]) != record.SHA256 {
		slog.Error("a file in custody is not the one that was taken in")
		return nil, outcomeUnavailable
	}
	return data, outcomeOK
}

var oneRange = regexp.MustCompile(`^bytes=(\d*)-(\d*)$`)

// readable says whether a Range asks for one part; anything else gets the whole.
func readable(asked string) bool {
	part := oneRange.FindStringSubmatch(asked)
	if part == nil || part[1]+part[2] == "" {
		return false
	}
	first, err1 := strconv.ParseInt(part[1], 10, 64)
	last, err2 := strconv.ParseInt(part[2], 10, 64)
	return err1 != nil || err2 != nil || first <= last
}

func (p *Part) file(w http.ResponseWriter, r *http.Request, _ Caller) {
	data, outcome := p.held(r.PathValue("key"))
	p.Metrics.APIRead("platform", "blobs", outcome)
	if outcome != outcomeOK {
		answer(w, r, http.StatusNotFound, outcome, nil)
		return
	}
	sum := sha256.Sum256(data)
	header := w.Header()
	header.Set("Content-Type", fileMediaType)
	header.Set("ETag", `"`+hex.EncodeToString(sum[:])+`"`)
	header.Set("Cache-Control", "private, no-store")
	header.Set("Content-Disposition", "inline")
	header.Set("X-Content-Type-Options", "nosniff")
	header.Set("Content-Security-Policy", "sandbox; default-src 'none'")
	header.Set("Cross-Origin-Resource-Policy", "same-origin")
	if !readable(r.Header.Get("Range")) {
		r.Header.Del("Range")
	}
	http.ServeContent(w, r, "", time.Time{}, bytes.NewReader(data))
}

var (
	digestShape = regexp.MustCompile(`^sha-256=:([A-Za-z0-9+/]{43}=):$`)
	uuidShape   = regexp.MustCompile(`^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$`)
)

func (p *Part) takeFile(w http.ResponseWriter, r *http.Request, _ Caller) {
	if len(r.Header.Values("Nora-Person")) > 0 {
		refuse(w, http.StatusForbidden, "different_person")
		return
	}
	key := strings.ToLower(r.PathValue("key"))
	said := digestShape.FindStringSubmatch(strings.TrimSpace(r.Header.Get("Content-Digest")))
	if !uuidShape.MatchString(key) || said == nil || len(r.Header.Values("Content-Digest")) != 1 {
		badRequest(w)
		return
	}
	data, status := readBody(w, r, bridge.MaxAttachmentBytes, fileReadTimeout)
	switch status {
	case http.StatusOK:
	case http.StatusRequestEntityTooLarge:
		refuse(w, status, "payload_too_large")
		return
	default:
		refuse(w, http.StatusServiceUnavailable, outcomeUnavailable)
		return
	}
	sum := sha256.Sum256(data)
	if base64.StdEncoding.EncodeToString(sum[:]) != said[1] {
		refuse(w, http.StatusBadRequest, "digest_mismatch")
		return
	}
	record, err := p.Custody.Put(key, bytes.NewReader(data), fileMediaType, "", "")
	if errors.Is(err, bridge.ErrKeyConflict) {
		refuse(w, http.StatusConflict, "key_taken")
		return
	}
	if err != nil {
		slog.ErrorContext(r.Context(), "a file could not be held")
		p.read(w, r, "platform", "uploads", outcomeUnavailable, nil)
		return
	}
	p.Metrics.Count("custody_spooled")
	p.read(w, r, "platform", "uploads", outcomeOK, fileItem{
		Key: record.Key, Hash: record.SHA256, MediaType: fileMediaType, Size: record.Size})
}
