package prim

import (
	"encoding/binary"
	"encoding/csv"
	"errors"
	"fmt"
	"math"
	"os"
	"path/filepath"
	"sort"
	"strconv"
	"uPIMulator/src/abi/encoding"
	"uPIMulator/src/misc"
)

const siftMetadataDimensions = 128
const siftMetadataMaxCandidates = 10000
const siftMetadataMaxK = 5

type siftMetadataNeighbor struct {
	position int
	distance float32
}

type SiftMetadataSearch struct {
	numDpus        int
	queryID        int
	minimumDay     int
	candidateLimit int
	query          []float32
	candidateIDs   []uint32
	candidates     [][]float32
	k              int
	expected       []siftMetadataNeighbor
}

func (this *SiftMetadataSearch) Init(commandLineParser *misc.CommandLineParser) {
	numChannels := int(commandLineParser.IntParameter("num_channels"))
	numRanksPerChannel := int(commandLineParser.IntParameter("num_ranks_per_channel"))
	numDpusPerRank := int(commandLineParser.IntParameter("num_dpus_per_rank"))
	params := commandLineParser.DataPrepParams()

	if len(params) != 4 {
		panic(errors.New("SIFT_METADATA_SEARCH expects query ID, minimum day, candidate limit, and K"))
	}
	if params[1] < 0 {
		panic(errors.New("minimum day must be nonnegative"))
	}
	if params[2] < 1 || params[2] > siftMetadataMaxCandidates {
		panic(errors.New("candidate limit must be in 1..10000"))
	}

	if params[3] < 1 || params[3] > siftMetadataMaxK {
		panic(errors.New("K must be in 1..5"))
	}

	datasetDir := os.Getenv("UPIMULATOR_SIFT_DIR")
	if datasetDir == "" {
		panic(errors.New("UPIMULATOR_SIFT_DIR is not set"))
	}
	base, err := readSiftFvecs(filepath.Join(datasetDir, "siftsmall_base.fvecs"))
	if err != nil {
		panic(err)
	}
	queries, err := readSiftFvecs(filepath.Join(datasetDir, "siftsmall_query.fvecs"))
	if err != nil {
		panic(err)
	}
	if params[0] < 0 || params[0] >= len(queries) {
		panic(errors.New("query ID is out of range"))
	}

	this.numDpus = numChannels * numRanksPerChannel * numDpusPerRank
	this.queryID = params[0]
	this.minimumDay = params[1]
	this.candidateLimit = params[2]
	this.k = params[3]
	this.query = queries[this.queryID]
	this.candidateIDs = make([]uint32, 0, this.candidateLimit)
	this.candidates = make([][]float32, 0, this.candidateLimit)

	metadataPath := os.Getenv("UPIMULATOR_METADATA_CSV")
	if metadataPath == "" {
		panic(errors.New("UPIMULATOR_METADATA_CSV is not set"))
	}
	uploadDays, err := readSiftUploadDays(metadataPath, len(base))
	if err != nil {
		panic(err)
	}
	for id, vector := range base {
		// Scan original IDs in order, using the date from the shared CSV.
		// This ascending packing order makes position ties match original-ID ties.
		if uploadDays[id] >= this.minimumDay {
			this.candidateIDs = append(this.candidateIDs, uint32(id))
			this.candidates = append(this.candidates, vector)
			if len(this.candidates) == this.candidateLimit {
				break
			}
		}
	}
	if len(this.candidates) == 0 {
		panic(errors.New("metadata filter selected no candidates"))
	}

	this.expected = this.cpuReference()
}

func (this *SiftMetadataSearch) InputDpuHost(execution int, dpuID int) map[string]*encoding.ByteStream {
	this.validate(execution, dpuID)
	config := siftMetadataWord32(uint32(len(this.candidates)))
	config.Merge(siftMetadataWord32(uint32(this.k)))
	return map[string]*encoding.ByteStream{"search_config": config}
}

// Expected output uses packed positions; Python validates/maps the actual DPU output.
func (this *SiftMetadataSearch) OutputDpuHost(execution int, dpuID int) map[string]*encoding.ByteStream {
	this.validate(execution, dpuID)
	result := new(encoding.ByteStream)
	result.Init()
	result.Merge(siftMetadataWord32(uint32(len(this.expected))))
	result.Merge(siftMetadataWord32(0)) // success status
	for rank := 0; rank < siftMetadataMaxK; rank++ {
		position := ^uint32(0)
		if rank < len(this.expected) {
			position = uint32(this.expected[rank].position)
		}
		result.Merge(siftMetadataWord32(position))
	}
	for rank := 0; rank < siftMetadataMaxK; rank++ {
		bits := uint32(0x7f7fffff) // FLT_MAX in unused slots
		if rank < len(this.expected) {
			bits = math.Float32bits(this.expected[rank].distance)
		}
		result.Merge(siftMetadataWord32(bits))
	}
	if os.Getenv("ANN_PRUNE_COUNTERS") == "1" {
		pruned, dimensions := this.pruningCounts()
		result.Merge(siftMetadataWord32(pruned))
		result.Merge(siftMetadataWord32(dimensions))
	}
	return map[string]*encoding.ByteStream{"search_output": result}
}

func (this *SiftMetadataSearch) InputDpuMramHeapPointerName(
	execution int,
	dpuID int,
) (int64, *encoding.ByteStream) {
	this.validate(execution, dpuID)
	input := new(encoding.ByteStream)
	input.Init()

	appendVector := func(vector []float32) {
		for _, value := range vector {
			bits := math.Float32bits(value)
			for shift := uint(0); shift < 32; shift += 8 {
				input.Append(uint8(bits >> shift))
			}
		}
	}
	appendVector(this.query)
	for _, vector := range this.candidates {
		appendVector(vector)
	}
	return 0, input
}

func (this *SiftMetadataSearch) OutputDpuMramHeapPointerName(
	execution int,
	dpuID int,
) (int64, *encoding.ByteStream) {
	this.validate(execution, dpuID)
	output := new(encoding.ByteStream)
	output.Init()
	return 0, output
}

func (this *SiftMetadataSearch) NumExecutions() int {
	return 1
}

func (this *SiftMetadataSearch) cpuReference() []siftMetadataNeighbor {
	neighbors := make([]siftMetadataNeighbor, 0, len(this.candidates))
	for candidate, vector := range this.candidates {
		distance := float32(0)
		for dimension := 0; dimension < siftMetadataDimensions; dimension++ {
			difference := this.query[dimension] - vector[dimension]
			distance += difference * difference
		}
		neighbors = append(neighbors, siftMetadataNeighbor{candidate, distance})
	}
	sort.Slice(neighbors, func(i, j int) bool {
		left, right := neighbors[i], neighbors[j]
		if left.distance == right.distance {
			return this.candidateIDs[left.position] < this.candidateIDs[right.position]
		}
		return left.distance < right.distance
	})
	if len(neighbors) > this.k {
		neighbors = neighbors[:this.k]
	}
	return neighbors
}

func (this *SiftMetadataSearch) validate(execution int, dpuID int) {
	if execution != 0 {
		panic(errors.New("execution must be zero"))
	}
	if dpuID < 0 || dpuID >= this.numDpus {
		panic(errors.New("DPU ID is out of range"))
	}
}

func siftMetadataWord32(value uint32) *encoding.ByteStream {
	stream := new(encoding.ByteStream)
	stream.Init()
	for shift := uint(0); shift < 32; shift += 8 {
		stream.Append(uint8(value >> shift))
	}
	return stream
}

func readSiftFvecs(path string) ([][]float32, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, fmt.Errorf("read %s: %w", path, err)
	}
	if len(data) < 4 {
		return nil, fmt.Errorf("empty or truncated fvecs file: %s", path)
	}
	dimensions := int(binary.LittleEndian.Uint32(data[:4]))
	if dimensions != siftMetadataDimensions {
		return nil, fmt.Errorf("%s has dimension %d, expected %d", path, dimensions, siftMetadataDimensions)
	}
	recordBytes := 4 * (dimensions + 1)
	if len(data)%recordBytes != 0 {
		return nil, fmt.Errorf("malformed fvecs file: %s", path)
	}

	rows := len(data) / recordBytes
	vectors := make([][]float32, rows)
	for row := 0; row < rows; row++ {
		offset := row * recordBytes
		rowDimensions := int(binary.LittleEndian.Uint32(data[offset : offset+4]))
		if rowDimensions != dimensions {
			return nil, fmt.Errorf("inconsistent dimension at row %d in %s", row, path)
		}
		vector := make([]float32, dimensions)
		for dimension := 0; dimension < dimensions; dimension++ {
			begin := offset + 4 + 4*dimension
			bits := binary.LittleEndian.Uint32(data[begin : begin+4])
			vector[dimension] = math.Float32frombits(bits)
		}
		vectors[row] = vector
	}
	return vectors, nil
}

// readSiftUploadDays returns days indexed by original database ID.
func readSiftUploadDays(path string, vectorCount int) ([]int, error) {
	const metadataCount = 10000
	if vectorCount != metadataCount {
		return nil, errors.New("shared metadata requires 10000 SIFT-small base vectors")
	}
	file, err := os.Open(path)
	if err != nil {
		return nil, err
	}
	defer file.Close()
	rows, err := csv.NewReader(file).ReadAll()
	if err != nil {
		return nil, fmt.Errorf("read metadata %s: %w", path, err)
	}
	if len(rows) != metadataCount+1 || len(rows[0]) != 2 ||
		rows[0][0] != "base_id" || rows[0][1] != "day_from_2000" {
		return nil, errors.New("metadata requires base_id,day_from_2000 header and 10000 records")
	}
	days := make([]int, metadataCount)
	seenDays := make([]bool, metadataCount)
	for id, row := range rows[1:] {
		baseID, idErr := strconv.Atoi(row[0])
		day, dayErr := strconv.Atoi(row[1])
		if idErr != nil || dayErr != nil || baseID != id ||
			day < 0 || day >= metadataCount || seenDays[day] {
			return nil, errors.New("metadata must contain ascending IDs and unique days in 0..9999")
		}
		days[id] = day
		seenDays[day] = true
	}
	return days, nil
}

// Diagnostic expected counts only. The exact reference above remains unpruned.
func (this *SiftMetadataSearch) pruningCounts() (uint32, uint32) {
	interval, err := strconv.Atoi(os.Getenv("ANN_PRUNE_INTERVAL"))
	if err != nil {
		panic(err)
	}
	switch interval {
	case 0, 1, 4, 8, 16, 32:
	default:
		panic(errors.New("invalid diagnostic pruning interval"))
	}
	if interval == 0 {
		return 0, uint32(len(this.candidates) * siftMetadataDimensions)
	}
	best := make([]float32, 0, this.k)
	var pruned, dimensions uint32
	for _, vector := range this.candidates {
		distance := float32(0)
		stopped := false
		for block := 0; block < siftMetadataDimensions; block += interval {
			for d := block; d < block+interval; d++ {
				difference := this.query[d] - vector[d]
				distance += difference * difference
			}
			dimensions += uint32(interval)
			if block+interval < siftMetadataDimensions && len(best) == this.k && distance > best[this.k-1] {
				pruned++
				stopped = true
				break
			}
		}
		if stopped {
			continue
		}
		rank := sort.Search(len(best), func(i int) bool { return best[i] > distance })
		if rank < this.k {
			if len(best) < this.k {
				best = append(best, 0)
			}
			copy(best[rank+1:], best[rank:])
			best[rank] = distance
		}
	}
	return pruned, dimensions
}
