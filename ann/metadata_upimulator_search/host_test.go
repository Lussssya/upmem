package prim

import (
	"encoding/binary"
	"math"
	"os"
	"testing"
)

func TestSiftPackedPositions(t *testing.T) {
	for _, test := range []struct{ count, k int }{{1, 1}, {2, 1}, {2, 5}} {
		count := test.count
		search := &SiftMetadataSearch{numDpus: 1, k: test.k, query: make([]float32, 128)}
		search.candidateIDs = []uint32{2383, 7573}[:count]
		search.candidates = make([][]float32, count)
		for i := range search.candidates {
			search.candidates[i] = make([]float32, 128)
			search.candidates[i][0] = 1
		}
		search.expected = search.cpuReference()
		numResults := count
		if test.k < count {
			numResults = test.k
		}
		if len(search.expected) != numResults {
			t.Fatal("wrong number of ranked results")
		}
		for rank, neighbor := range search.expected {
			if neighbor.position != rank || neighbor.distance != 1 {
				t.Fatal("equal distances must rank by ascending packed position")
			}
		}
		_, input := search.InputDpuMramHeapPointerName(0, 0)
		expected := make([]byte, 512*(1+count))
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
		expectedOutput := make([]byte, 48)
		binary.LittleEndian.PutUint32(expectedOutput, uint32(numResults))
		for rank := 0; rank < siftMetadataMaxK; rank++ {
			position, bits := ^uint32(0), uint32(0x7f7fffff)
			if rank < numResults {
				position, bits = uint32(rank), math.Float32bits(1)
			}
			binary.LittleEndian.PutUint32(expectedOutput[8+rank*4:], position)
			binary.LittleEndian.PutUint32(expectedOutput[28+rank*4:], bits)
		}
		if os.Getenv("ANN_PRUNE_COUNTERS") == "1" {
			counts := make([]byte, 8)
			binary.LittleEndian.PutUint32(counts[4:], uint32(count*128))
			expectedOutput = append(expectedOutput, counts...)
		}
		if output.Size() != int64(len(expectedOutput)) {
			t.Fatal("output size changed")
		}
		for i, value := range expectedOutput {
			if output.Get(i) != value {
				t.Fatalf("output byte %d differs", i)
			}
		}
	}
}
