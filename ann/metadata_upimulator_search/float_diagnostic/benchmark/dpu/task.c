#include <defs.h>
#include <stdint.h>

#define INPUT_COUNT 10U
#define RESULT_COUNT 10U

__host uint32_t float_inputs[INPUT_COUNT];
__host uint32_t float_results[RESULT_COUNT];

static float from_bits(uint32_t bits)
{
    union {
        uint32_t bits;
        float value;
    } converter;

    converter.bits = bits;
    return converter.value;
}

static uint32_t to_bits(float value)
{
    union {
        float value;
        uint32_t bits;
    } converter;

    converter.value = value;
    return converter.bits;
}

int main(void)
{
    float zero = from_bits(float_inputs[0]);
    float forty_three = from_bits(float_inputs[1]);
    float eleven = from_bits(float_inputs[2]);
    float one_hundred = from_bits(float_inputs[3]);
    float negative_hundred = from_bits(float_inputs[4]);
    float negative_three = from_bits(float_inputs[5]);
    float three = from_bits(float_inputs[6]);
    float four = from_bits(float_inputs[7]);
    float maximum = from_bits(float_inputs[8]);
    float one = from_bits(float_inputs[9]);

    float_results[0] = to_bits(zero - forty_three);
    float_results[1] = to_bits(eleven - one_hundred);
    float_results[2] = to_bits(eleven + negative_hundred);
    float_results[3] = to_bits(negative_three * four);
    float_results[4] = to_bits(three * four);
    float_results[5] = to_bits(three + four);
    float_results[6] = to_bits(one_hundred - eleven);
    float_results[7] = to_bits(zero + from_bits(float_inputs[1] ^ 0x80000000U));
    float_results[8] = to_bits(zero * forty_three);
    float_results[9] = to_bits(maximum + one);
    return 0;
}
