package prim

import (
	"fmt"
	"os"
	"path/filepath"
	"uPIMulator/src/abi/encoding"
	"uPIMulator/src/misc"
)

// SiftResidentSearch transfers the complete database, an independent WRAM
// query, and the reference output required by the simulator's comparison hook.
type SiftResidentSearch struct {
	dir string
}

func (search *SiftResidentSearch) Init(parser *misc.CommandLineParser) {
	for _, option := range []string{"num_channels", "num_ranks_per_channel"} {
		if parser.IntParameter(option) != 1 {
			panic("SIFT_RESIDENT_SEARCH requires one channel and one rank")
		}
	}
	switch parser.IntParameter("num_tasklets") {
	case 1, 2, 4, 8, 16:
	default:
		panic("SIFT_RESIDENT_SEARCH requires 1, 2, 4, 8 or 16 tasklets per DPU")
	}
	switch parser.IntParameter("num_dpus_per_rank") {
	case 1, 2, 4, 8:
	default:
		panic("SIFT_RESIDENT_SEARCH requires 1, 2, 4 or 8 DPUs")
	}
	search.dir = os.Getenv("UPIMULATOR_RESIDENT_INPUT")
	if search.dir == "" {
		panic("UPIMULATOR_RESIDENT_INPUT must name the prepared input directory")
	}
}

func (search *SiftResidentSearch) stream(name string) *encoding.ByteStream {
	data, err := os.ReadFile(filepath.Join(search.dir, name))
	if err != nil {
		panic(err)
	}
	stream := new(encoding.ByteStream)
	stream.Init()
	for _, value := range data {
		stream.Append(value)
	}
	return stream
}

func (search *SiftResidentSearch) InputDpuHost(execution, dpuID int) map[string]*encoding.ByteStream {
	return map[string]*encoding.ByteStream{
		"resident_query":           search.stream("query.bin"),
		"resident_partition_count": search.dpuStream(dpuID, "count.bin"),
	}
}

func (search *SiftResidentSearch) OutputDpuHost(execution, dpuID int) map[string]*encoding.ByteStream {
	return map[string]*encoding.ByteStream{"resident_result": search.dpuStream(dpuID, "expected.bin")}
}

func (search *SiftResidentSearch) InputDpuMramHeapPointerName(execution, dpuID int) (int64, *encoding.ByteStream) {
	return 0, search.dpuStream(dpuID, "database.bin")
}

func (search *SiftResidentSearch) OutputDpuMramHeapPointerName(execution, dpuID int) (int64, *encoding.ByteStream) {
	stream := new(encoding.ByteStream)
	stream.Init()
	return 0, stream
}

func (search *SiftResidentSearch) dpuStream(dpuID int, name string) *encoding.ByteStream {
	return search.stream(filepath.Join(fmt.Sprintf("dpu-%d", dpuID), name))
}

func (search *SiftResidentSearch) NumExecutions() int {
	return 1
}
