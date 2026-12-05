package prim

import (
	"errors"
	"math"
	"uPIMulator/src/abi/encoding"
	"uPIMulator/src/misc"
)

type FloatDiagnostic struct {
	numDpus  int
	inputs   []uint32
	expected []uint32
}

func (this *FloatDiagnostic) Init(commandLineParser *misc.CommandLineParser) {
	this.numDpus = int(commandLineParser.IntParameter("num_channels")) *
		int(commandLineParser.IntParameter("num_ranks_per_channel")) *
		int(commandLineParser.IntParameter("num_dpus_per_rank"))

	values := []float32{0, 43, 11, 100, -100, -3, 3, 4, math.MaxFloat32, 1}
	this.inputs = make([]uint32, len(values))
	for index, value := range values {
		this.inputs[index] = math.Float32bits(value)
	}
	this.expected = []uint32{
		math.Float32bits(values[0] - values[1]),
		math.Float32bits(values[2] - values[3]),
		math.Float32bits(values[2] + values[4]),
		math.Float32bits(values[5] * values[7]),
		math.Float32bits(values[6] * values[7]),
		math.Float32bits(values[6] + values[7]),
		math.Float32bits(values[3] - values[2]),
		math.Float32bits(values[0] + -values[1]),
		math.Float32bits(values[0] * values[1]),
		math.Float32bits(values[8] + values[9]),
	}
}

func (this *FloatDiagnostic) InputDpuHost(execution int, dpuID int) map[string]*encoding.ByteStream {
	this.validate(execution, dpuID)
	return map[string]*encoding.ByteStream{"float_inputs": floatDiagnosticWords(this.inputs)}
}

func (this *FloatDiagnostic) OutputDpuHost(execution int, dpuID int) map[string]*encoding.ByteStream {
	this.validate(execution, dpuID)
	return map[string]*encoding.ByteStream{"float_results": floatDiagnosticWords(this.expected)}
}

func (this *FloatDiagnostic) InputDpuMramHeapPointerName(execution int, dpuID int) (int64, *encoding.ByteStream) {
	this.validate(execution, dpuID)
	stream := new(encoding.ByteStream)
	stream.Init()
	return 0, stream
}

func (this *FloatDiagnostic) OutputDpuMramHeapPointerName(execution int, dpuID int) (int64, *encoding.ByteStream) {
	this.validate(execution, dpuID)
	stream := new(encoding.ByteStream)
	stream.Init()
	return 0, stream
}

func (this *FloatDiagnostic) NumExecutions() int { return 1 }

func (this *FloatDiagnostic) validate(execution int, dpuID int) {
	if execution != 0 || dpuID < 0 || dpuID >= this.numDpus {
		panic(errors.New("invalid FLOAT_DIAGNOSTIC execution or DPU ID"))
	}
}

func floatDiagnosticWords(values []uint32) *encoding.ByteStream {
	stream := new(encoding.ByteStream)
	stream.Init()
	for _, value := range values {
		for shift := uint(0); shift < 32; shift += 8 {
			stream.Append(uint8(value >> shift))
		}
	}
	return stream
}
