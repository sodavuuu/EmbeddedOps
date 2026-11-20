#include "uart.h"

void uart_init(void)
{
    /* Disable UART0 before configuration */
    UART0_CTL = 0U;

    /* 115200 baud assuming 16 MHz clock (ignored by QEMU, required by silicon) */
    UART0_IBRD = 8U;
    UART0_FBRD = 44U;

    /* 8-bit word length, FIFO enabled, 1 stop bit, no parity */
    UART0_LCRH = (0x3U << 5) | (1U << 4);

    /* Enable UART0, TX, and RX */
    UART0_CTL = UART_CTL_UARTEN | UART_CTL_TXE | UART_CTL_RXE;
}

void uart_putc(char c)
{
    /* Wait while Transmit FIFO is full */
    while ((UART0_FR & UART_FR_TXFF) != 0U) {
    }
    UART0_DR = (uint32_t)(uint8_t)c;
}

void uart_puts(const char *s)
{
    if (s == 0) {
        return;
    }
    while (*s != '\0') {
        if (*s == '\n') {
            uart_putc('\r');
        }
        uart_putc(*s++);
    }
}

char uart_getc(void)
{
    /* Wait while Receive FIFO is empty */
    while ((UART0_FR & UART_FR_RXFE) != 0U) {
    }
    return (char)(UART0_DR & 0xFFU);
}

int uart_read_line(char *buf, int max_len)
{
    int idx = 0;

    if (buf == 0 || max_len <= 1) {
        return 0;
    }

    while (1) {
        char c = uart_getc();
        if (c == '\n' || c == '\r') {
            if (idx == 0) {
                /* Skip leading empty CR/LF pairs */
                continue;
            }
            break;
        }
        if (idx < (max_len - 1)) {
            buf[idx++] = c;
        }
    }

    buf[idx] = '\0';
    return idx;
}

void uart_print_uint(uint32_t val)
{
    char digits[12];
    int pos = 0;

    if (val == 0U) {
        uart_putc('0');
        return;
    }

    while (val > 0U && pos < (int)sizeof(digits)) {
        digits[pos++] = (char)('0' + (val % 10U));
        val /= 10U;
    }

    while (pos > 0) {
        uart_putc(digits[--pos]);
    }
}

void uart_print_hex8(uint8_t val)
{
    static const char hex_chars[] = "0123456789ABCDEF";
    uart_putc('0');
    uart_putc('x');
    uart_putc(hex_chars[(val >> 4) & 0x0FU]);
    uart_putc(hex_chars[val & 0x0FU]);
}
