import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "@/lib/utils";

export const buttonVariants = cva(
  "inline-flex max-w-full items-center justify-center gap-2 whitespace-normal text-center border border-transparent font-semibold leading-5 transition-all duration-150 cursor-pointer enabled:active:translate-y-px disabled:opacity-50 disabled:shadow-none disabled:cursor-not-allowed focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-accent)] focus-visible:ring-offset-2 [&_svg]:size-4 [&_svg]:shrink-0",
  {
    variants: {
      variant: {
        primary:
          "bg-[var(--color-accent)] text-white shadow-sm enabled:hover:bg-[var(--color-accent-hover)] enabled:hover:shadow-md",
        secondary:
          "border-[var(--color-border-strong)] bg-[var(--color-surface)] text-[var(--color-text-primary)] shadow-sm enabled:hover:bg-[var(--color-surface-raised)]",
        ghost:
          "bg-transparent text-[var(--color-text-secondary)] hover:bg-[var(--color-surface-raised)] hover:text-[var(--color-text-primary)]",
        outline:
          "border-[var(--color-border-strong)] bg-[var(--color-accent-soft)] text-[var(--color-accent-hover)] shadow-sm enabled:hover:border-[var(--color-accent)] enabled:hover:bg-[var(--color-surface-raised)]",
        danger:
          "bg-[var(--color-danger)] text-white hover:opacity-90 focus:ring-[var(--color-danger)]",
      },
      size: {
        sm: "min-h-7 px-3 py-1 text-xs rounded-[var(--radius-sm)]",
        md: "min-h-10 px-4 py-2 text-sm rounded-[var(--radius-md)]",
        lg: "min-h-11 px-6 py-2.5 text-sm rounded-[var(--radius-md)]",
      },
    },
    defaultVariants: {
      variant: "primary",
      size: "md",
    },
  }
);

interface ButtonProps
  extends React.ButtonHTMLAttributes<HTMLButtonElement>,
    VariantProps<typeof buttonVariants> {}

export function Button({ className, variant, size, ...props }: ButtonProps) {
  return (
    <button className={cn(buttonVariants({ variant, size }), className)} {...props} />
  );
}
