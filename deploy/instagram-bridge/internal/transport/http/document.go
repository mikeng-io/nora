package httptransport

// The contract document this bridge serves, and its request bodies held to it. `make api-contract`
// writes the copy here, which the image is built with, from nora/web/contract/platform.json and this
// bridge's entry of platform-bridges.json.

import (
	_ "embed"
	"encoding/json"
	"math"
	"regexp"
	"slices"
	"time"
	"unicode/utf8"
)

//go:embed contract.json
var contractJSON []byte

type object = map[string]any

// contract is the document as it was read once.
var contract = readContract(contractJSON)

type document struct {
	schemas     object
	unsupported []any
	operationID object // the form of the id an operation is read back by
	patterns    map[string]*regexp.Regexp
}

// readContract panics on a document that is none: it is built into the program.
func readContract(raw []byte) *document {
	var doc struct {
		Paths      map[string]map[string]object
		Components struct{ Schemas object }
	}
	if err := json.Unmarshal(raw, &doc); err != nil {
		panic("the contract document cannot be read: " + err.Error())
	}
	d := &document{schemas: doc.Components.Schemas, patterns: map[string]*regexp.Regexp{}}
	d.unsupported, _ = doc.Paths["/v1/platform/operations"]["post"]["x-nora-unsupported"].([]any)
	parameters, _ := doc.Paths["/v1/platform/operations/{id}"]["get"]["parameters"].([]any)
	if len(parameters) != 1 {
		panic("the contract document does not say what an operation is read back by")
	}
	d.operationID, _ = parameters[0].(object)["schema"].(object)
	d.compile(d.operationID)
	for _, schema := range d.schemas {
		d.compile(schema)
	}
	return d
}

func (d *document) compile(value any) {
	switch v := value.(type) {
	case object:
		if pattern, ok := v["pattern"].(string); ok {
			d.patterns[pattern] = regexp.MustCompile(pattern)
		}
		for _, part := range v {
			d.compile(part)
		}
	case []any:
		for _, part := range v {
			d.compile(part)
		}
	}
}

// accepts says whether body is what the document names `name`. A name it does not have accepts
// nothing.
func (d *document) accepts(name string, body any) bool {
	schema, ok := d.schemas[name].(object)
	return ok && d.fits(schema, body)
}

// offers says whether the document leaves the kind out of what this bridge does not do.
func (d *document) offers(kind string) bool { return !slices.Contains(d.unsupported, any(kind)) }

// fits holds a value to a schema, in the words the bodies of this document use; a test finds one
// it does not know. Numbers are json.Number.
func (d *document) fits(schema object, value any) bool {
	if ref, ok := schema["$ref"].(string); ok {
		return d.accepts(ref[len("#/components/schemas/"):], value)
	}
	if forms, ok := schema["anyOf"].([]any); ok {
		return slices.ContainsFunc(forms, func(form any) bool { return d.fits(form.(object), value) })
	}
	if want, ok := schema["const"]; ok && value != want {
		return false
	}
	if among, ok := schema["enum"].([]any); ok && !slices.Contains(among, value) {
		return false
	}
	switch schema["type"] {
	case "null":
		return value == nil
	case "boolean":
		_, ok := value.(bool)
		return ok
	case "integer":
		number, ok := value.(json.Number)
		if !ok {
			return false
		}
		n, err := number.Int64()
		return err == nil && float64(n) >= bound(schema, "minimum", math.Inf(-1)) &&
			float64(n) <= bound(schema, "maximum", math.Inf(1))
	case "string":
		return d.fitsString(schema, value)
	case "array":
		items, ok := value.([]any)
		if !ok || !within(schema, len(items), "minItems", "maxItems") {
			return false
		}
		of, _ := schema["items"].(object)
		return !slices.ContainsFunc(items, func(item any) bool { return !d.fits(of, item) })
	case "object":
		return d.fitsObject(schema, value)
	}
	return true
}

func (d *document) fitsString(schema object, value any) bool {
	text, ok := value.(string)
	if !ok || !within(schema, utf8.RuneCountInString(text), "minLength", "maxLength") {
		return false
	}
	if pattern, ok := schema["pattern"].(string); ok && !d.patterns[pattern].MatchString(text) {
		return false
	}
	if schema["format"] == "date-time" {
		_, err := time.Parse(time.RFC3339Nano, text)
		return err == nil
	}
	return true
}

func (d *document) fitsObject(schema object, value any) bool {
	fields, ok := value.(object)
	if !ok {
		return false
	}
	required, _ := schema["required"].([]any)
	for _, name := range required {
		if _, there := fields[name.(string)]; !there {
			return false
		}
	}
	known, _ := schema["properties"].(object)
	for name, field := range fields {
		shape, ok := known[name].(object)
		if !ok {
			if shape, ok = schema["additionalProperties"].(object); !ok {
				return false
			}
		}
		if !d.fits(shape, field) {
			return false
		}
	}
	return true
}

func bound(schema object, word string, otherwise float64) float64 {
	if n, ok := schema[word].(float64); ok {
		return n
	}
	return otherwise
}

func within(schema object, size int, least, most string) bool {
	return float64(size) >= bound(schema, least, 0) && float64(size) <= bound(schema, most, math.Inf(1))
}
