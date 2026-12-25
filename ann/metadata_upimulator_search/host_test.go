package prim

import (
	"encoding/binary"
	"math"
	"os"
	"testing"
)

func TestSiftPackedPositions(t *testing.T) {
	for _, count := range []int{1, 2} {
		search := &SiftMetadataSearch{numDpus: 1, query: make([]float32, 128)}
		search.candidateIDs = []uint32{2383, 7573}[:count]
		search.candidates = make([][]float32, count)
		for i := range search.candidates {
			search.candidates[i] = make([]float32, 128)
			search.candidates[i][0] = 1
		}
		search.expectedPosition, search.expectedBits = search.cpuReference()
		if search.expectedPosition != 0 || search.expectedBits != math.Float32bits(1) {
			t.Fatal("equal distances must choose packed position zero")
		}
		_, input := search.InputDpuMramHeapPointerName(0, 0)
		expected := make([]byte, 1536)
		for i := 0; i < count; i++ {
			binary.LittleEndian.PutUint32(expected[512+i*512:], math.Float32bits(1))
		}
		if input.Size() != int64(len(expected)) {
			t.Fatal("unexpected MRAM size; IDs must not be serialized")
		}
		for i, value := range expected {
			if input.Get(i) != value {
				t.Fatalf("MRAM byte %d differs", i)
			}
		}
		output := search.OutputDpuHost(0, 0)["search_output"]
		expectedSize := int64(8)
		if os.Getenv("ANN_PRUNE_COUNTERS") == "1" {
			expectedSize = 16
			counts := make([]byte, 8)
			binary.LittleEndian.PutUint32(counts[4:], uint32(count*128))
			for i, value := range counts {
				if output.Get(8+i) != value {
					t.Fatal("equal-distance diagnostic counts differ")
				}
			}
		}
		if output.Size() != expectedSize {
			t.Fatal("output size changed")
		}
		for i := 0; i < 4; i++ {
			if output.Get(i) != 0 {
				t.Fatal("expected output must contain position, not original ID")
			}
		}
	}
}
