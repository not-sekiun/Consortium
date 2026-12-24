package main

import "throwaway/provider/pb"

func str(v string) *pb.Primitive {
	return &pb.Primitive{Value: &pb.Primitive_StringValue{StringValue: v}}
}
func num(v int64) *pb.Primitive {
	return &pb.Primitive{Value: &pb.Primitive_IntegerValue{IntegerValue: v}}
}
func flt(v float64) *pb.Primitive {
	return &pb.Primitive{Value: &pb.Primitive_FloatValue{FloatValue: v}}
}
func boolean(v bool) *pb.Primitive {
	return &pb.Primitive{Value: &pb.Primitive_BooleanValue{BooleanValue: v}}
}

func list(v ...*pb.Primitive) *pb.PrimitiveList { return &pb.PrimitiveList{Values: v} }
func dict(v map[string]*pb.Primitive) *pb.PrimitiveMap {
	return &pb.PrimitiveMap{Values: v}
}

func single(name, description string, required bool, o *pb.SingleValueOption) *pb.OptionSpec {
	return &pb.OptionSpec{Name: name, Description: description, Required: required,
		Type: &pb.OptionSpec_SingleValue{SingleValue: o}}
}
func listOf(name, description string, required bool, o *pb.ListValueOption) *pb.OptionSpec {
	return &pb.OptionSpec{Name: name, Description: description, Required: required,
		Type: &pb.OptionSpec_ListValue{ListValue: o}}
}
func choice(name, description string, o *pb.ChoiceValueOption) *pb.OptionSpec {
	return &pb.OptionSpec{Name: name, Description: description, Required: true,
		Type: &pb.OptionSpec_ChoiceValue{ChoiceValue: o}}
}
func dictOf(name, description string, o *pb.DictionaryValueOption) *pb.OptionSpec {
	return &pb.OptionSpec{Name: name, Description: description, Required: true,
		Type: &pb.OptionSpec_DictionaryValue{DictionaryValue: o}}
}

// Every kind of option, with every value type and every constraint used at least once.
func options() []*pb.OptionSpec {
	const (
		anyType = pb.ValueType_VALUE_TYPE_UNSPECIFIED
		text    = pb.ValueType_VALUE_TYPE_STRING
		integer = pb.ValueType_VALUE_TYPE_INTEGER
		float   = pb.ValueType_VALUE_TYPE_FLOAT
		truth   = pb.ValueType_VALUE_TYPE_BOOLEAN
	)
	return []*pb.OptionSpec{
		// ---- Single values ----
		single("greeting", "Text to print: length and regex.", true, &pb.SingleValueOption{
			DefaultValue: str("Hello, world"),
			Constraints: &pb.PrimitiveConstraints{ValueType: text, MinimumLength: new(uint32(1)),
				MaximumLength: new(uint32(64)), Regex: new(`^[^\r\n]+$`)}}),
		single("count", "Integer between two excluded bounds.", true, &pb.SingleValueOption{
			DefaultValue: num(3),
			Constraints:  &pb.PrimitiveConstraints{ValueType: integer, GreaterThan: new(0.0), LessThan: new(100.0)}}),
		single("big_integer", "Integer that a double cannot hold.", true, &pb.SingleValueOption{
			DefaultValue: num(9007199254740993), Constraints: &pb.PrimitiveConstraints{ValueType: integer}}),
		single("ratio", "Float between two included bounds.", true, &pb.SingleValueOption{
			DefaultValue: flt(0.5),
			Constraints:  &pb.PrimitiveConstraints{ValueType: float, GreaterThanOrEqualTo: new(0.0), LessThanOrEqualTo: new(1.0)}}),
		single("verbose", "Boolean.", true, &pb.SingleValueOption{
			DefaultValue: boolean(false), Constraints: &pb.PrimitiveConstraints{ValueType: truth}}),
		single("anything", "A value of any type.", true, &pb.SingleValueOption{DefaultValue: str("any")}),
		single("optional_note", "Optional, without a default.", false, &pb.SingleValueOption{
			Constraints: &pb.PrimitiveConstraints{ValueType: text}}),

		// ---- Lists ----
		listOf("tags", "1 to 4 distinct strings.", true, &pb.ListValueOption{
			DefaultValue: list(str("alpha"), str("beta")),
			Constraints: &pb.PrimitiveConstraints{ValueType: text, MinimumLength: new(uint32(2)),
				MaximumLength: new(uint32(10)), Regex: new(`^[a-z]+$`)},
			MinimumElements: new(uint32(1)), MaximumElements: new(uint32(4))}),
		listOf("ports", "Integers, duplicates allowed.", true, &pb.ListValueOption{
			DefaultValue:    list(num(80), num(80), num(443)),
			Constraints:     &pb.PrimitiveConstraints{ValueType: integer, GreaterThanOrEqualTo: new(1.0), LessThanOrEqualTo: new(65535.0)},
			AllowDuplicates: true}),
		listOf("weights", "Floats.", true, &pb.ListValueOption{
			DefaultValue: list(flt(0.25), flt(0.75)), Constraints: &pb.PrimitiveConstraints{ValueType: float}}),
		listOf("flags", "Booleans.", true, &pb.ListValueOption{
			DefaultValue: list(boolean(true), boolean(true)), AllowDuplicates: true,
			Constraints: &pb.PrimitiveConstraints{ValueType: truth}}),
		listOf("mixed_list", "Values of any type.", true, &pb.ListValueOption{
			DefaultValue: list(str("a"), num(2), flt(2.5), boolean(true))}),
		listOf("optional_list", "Optional, without a default.", false, &pb.ListValueOption{}),

		// ---- Choices ----
		choice("target_os", "The operating system to compile for.", &pb.ChoiceValueOption{
			DefaultValue: str("windows"), AvailableValues: []*pb.Primitive{str("windows"), str("linux"), str("darwin")}}),
		choice("mixed_choice", "Choices of different types.", &pb.ChoiceValueOption{
			DefaultValue: str("auto"), AvailableValues: []*pb.Primitive{str("auto"), num(2), flt(2.5), boolean(true)}}),

		// ---- Toggleable choices ----
		{Name: "features", Description: "Choices to turn on or off.", Required: true,
			Type: &pb.OptionSpec_ToggleableChoicesValue{ToggleableChoicesValue: &pb.ToggleableChoicesValueOption{
				DefaultValue:    map[string]bool{"colour": true, "banner": false, "timing": false},
				AvailableValues: []string{"colour", "banner", "timing"}}}},

		// ---- Dictionaries ----
		dictOf("headers", "Strings, with a regex for keys and one for values.", &pb.DictionaryValueOption{
			DefaultValue: dict(map[string]*pb.Primitive{"X-Test": str("yes")}),
			KeyRegex:     new(`^[A-Za-z-]+$`), ValueType: text, ValueRegex: new(`^[ -~]+$`)}),
		dictOf("limits", "Integers.", &pb.DictionaryValueOption{
			DefaultValue: dict(map[string]*pb.Primitive{"cpu": num(2)}), ValueType: integer}),
		dictOf("scales", "Floats.", &pb.DictionaryValueOption{
			DefaultValue: dict(map[string]*pb.Primitive{"x": flt(1.5)}), ValueType: float}),
		dictOf("switches", "Booleans.", &pb.DictionaryValueOption{
			DefaultValue: dict(map[string]*pb.Primitive{"on": boolean(true)}), ValueType: truth}),
		dictOf("mixed_dict", "Values of any type.", &pb.DictionaryValueOption{ValueType: anyType,
			DefaultValue: dict(map[string]*pb.Primitive{"s": str("x"), "i": num(1), "f": flt(1.5), "b": boolean(false)})}),
	}
}
