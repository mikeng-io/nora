package httptransport

// Who may ask the bridge by Nora's API: each caller by what recognises its credential, never by the
// credential (docs/design/api/callers.md). nora/web/v1/services.py is the same in Python.

import (
	"crypto/sha256"
	"crypto/subtle"
	"encoding/hex"
	"errors"
	"fmt"
	"net/http"
	"regexp"
	"slices"
	"strings"
)

// The settings that hold a recogniser, as every bridge names them.
const (
	RecogniserEnv           = "NORA_BRIDGE_RECOGNISER"
	ProjectionRecogniserEnv = "NORA_BRIDGE_PROJECTION_RECOGNISER"
	OperatorRecogniserEnv   = "NORA_BRIDGE_OPERATOR_RECOGNISER"
)

// Caller is one known caller and how far it reaches.
type Caller struct {
	Name string
	// Operator asks for the health, and for nothing else of it.
	Operator bool
	// Only is the collections of `platform` a service may read, when it is not registered for all of
	// the contract; it then submits nothing.
	Only []string
}

// Nora is registered for the whole of the contract, and her operations keep their id as it is.
var Nora = Caller{Name: "nora"}

// Projection publishes which rooms are allowed.
var Projection = Caller{Name: "bridge-projection", Only: []string{"own-accounts", "rooms"}}

var operator = Caller{Name: "operator", Operator: true}

func (c Caller) whole() bool { return !c.Operator && c.Only == nil }

func (c Caller) reads(collection string) bool {
	return !c.Operator && (c.Only == nil || slices.Contains(c.Only, collection))
}

// actionID is the identity of the caller's operation in the ledger: it is that caller's alone, and
// `/` is in no operation's id.
func (c Caller) actionID(operation string) string {
	if c.Name == Nora.Name {
		return operation
	}
	return c.Name + "/" + operation
}

// Callers is everybody the bridge knows.
type Callers struct {
	known []recognised
}

type recognised struct {
	digest [sha256.Size]byte
	caller Caller
}

var (
	recogniserShape = regexp.MustCompile(`^sha256:[0-9a-f]{64}$`)
	credentialShape = regexp.MustCompile(`^nora_service_[A-Za-z0-9_-]{43}$`)
)

// CallersFromEnv is whoever has a recogniser in the settings. One that is missing leaves its caller
// out; one that is none, or is another's, is an error. No error names a value.
func CallersFromEnv(getenv func(string) string) (*Callers, error) {
	callers := &Callers{}
	for _, one := range []struct {
		caller Caller
		name   string
	}{{Nora, RecogniserEnv}, {Projection, ProjectionRecogniserEnv}, {operator, OperatorRecogniserEnv}} {
		if recogniser := strings.TrimSpace(getenv(one.name)); recogniser != "" {
			if err := callers.Add(one.caller, recogniser); err != nil {
				return nil, fmt.Errorf("%s: %w", one.name, err)
			}
		}
	}
	return callers, nil
}

// Add registers one caller.
func (c *Callers) Add(caller Caller, recogniser string) error {
	if !recogniserShape.MatchString(recogniser) {
		return errors.New("it is not `sha256:` and 64 lowercase hex digits")
	}
	one := recognised{caller: caller}
	if _, err := hex.Decode(one.digest[:], []byte(recogniser[len("sha256:"):])); err != nil {
		return errors.New("it is not `sha256:` and 64 lowercase hex digits")
	}
	for _, other := range c.known {
		if other.digest == one.digest {
			return fmt.Errorf("%s and %s share one credential", other.caller.Name, caller.Name)
		}
	}
	c.known = append(c.known, one)
	return nil
}

// NoneIs refuses a bearer of the older addresses that is also a caller's credential here: it would
// open both. The error names the setting, never the value.
func (c *Callers) NoneIs(bearers map[string]string) error {
	for name, bearer := range bearers {
		digest := sha256.Sum256([]byte(bearer))
		for _, one := range c.known {
			if subtle.ConstantTimeCompare(digest[:], one.digest[:]) == 1 {
				return fmt.Errorf("%s is the credential of %s as well", name, one.caller.Name)
			}
		}
	}
	return nil
}

// Knows says whether the named caller has a credential here.
func (c *Callers) Knows(name string) bool {
	return slices.ContainsFunc(c.known, func(one recognised) bool { return one.caller.Name == name })
}

// identify compares with everybody known, so that how long it takes says nothing of whom it is.
func (c *Callers) identify(r *http.Request) (Caller, bool) {
	said := r.Header.Values("Authorization")
	if len(said) != 1 {
		return Caller{}, false
	}
	credential, bearer := strings.CutPrefix(said[0], "Bearer ")
	if !bearer || !credentialShape.MatchString(credential) {
		return Caller{}, false
	}
	presented := sha256.Sum256([]byte(credential))
	var found Caller
	known := false
	for _, one := range c.known {
		if subtle.ConstantTimeCompare(presented[:], one.digest[:]) == 1 {
			found, known = one.caller, true
		}
	}
	return found, known
}
