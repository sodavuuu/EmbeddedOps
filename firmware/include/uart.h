#ifndef UART_H
#define UART_H

#include <stdint.h>

/*
 * TI Stellaris LM3S6965 UART0 Memory-Mapped I/O Registers
 * Base Address: 0x4000C000
 */
#define UART0_BASE  0x4000C000UL
#define UART0_DR    (*((volatile uint32_t *)(UART0_BASE + 0x000UL)))
#define UART0_FR    (*((volatile uint32_t *)(UART0_BASE + 0x018UL)))
#define UART0_IBRD  (*((volatile uint32_t *)(UART0_BASE + 0x024UL)))
#define UART0_FBRD  (*((volatile uint32_t *)(UART0_BASE + 0x028UL)))
#define UART0_LCRH  (*((volatile uint32_t *)(UART0_BASE + 0x02CUL)))
#define UART0_CTL   (*((volatile uint32_t *)(UART0_BASE + 0x030UL)))

/* UART Flag Register (UART0_FR) bit masks */
#define UART_FR_RXFE (1U << 4) /* Receive FIFO Empty */
#define UART_FR_TXFF (1U << 5) /* Transmit FIFO Full */

/* UART Control Register (UART0_CTL) bit masks */
#define UART_CTL_UARTEN (1U << 0)
#define UART_CTL_TXE    (1U << 8)
#define UART_CTL_RXE    (1U << 9)

void uart_init(void);
void uart_putc(char c);
void uart_puts(const char *s);
char uart_getc(void);
int  uart_read_line(char *buf, int max_len);
void uart_print_uint(uint32_t val);
void uart_print_hex8(uint8_t val);

#endif /* UART_H */
