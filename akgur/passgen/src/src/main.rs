use rand::seq::SliceRandom;
use std::env;
use std::fs;
use std::io::{self, IsTerminal};
use std::process;

const RESET: &str = "\x1b[0m";
const BOLD: &str = "\x1b[1m";
const CYAN: &str = "\x1b[36m";
const GREEN: &str = "\x1b[32m";
const YELLOW: &str = "\x1b[33m";
const MAGENTA: &str = "\x1b[35m";
const RED: &str = "\x1b[31m";

fn print_help() {
    println!(
        "{BOLD}{CYAN}passgen{RESET} — fast CLI password generator for Termux

{BOLD}{YELLOW}USAGE:{RESET}
  passgen [OPTIONS]

{BOLD}{YELLOW}OPTIONS:{RESET}
  {GREEN}-l, --length <N>{RESET}      Password length (default: 16)
  {GREEN}-c, --count <N>{RESET}       Number of passwords to generate (default: 1)
  {GREEN}-s, --sets <SETS>{RESET}     Character sets to include:
                          {CYAN}l{RESET} - lowercase letters (a-z)
                          {CYAN}u{RESET} - uppercase letters (A-Z)
                          {CYAN}d{RESET} - digits (0-9)
                          {CYAN}p{RESET} - special symbols (!@#$%^&*...)
                        (default: ludp)
  {GREEN}--chars <STRING>{RESET}      Use custom character string
  {GREEN}--char-file <PATH>{RESET}    Read allowed characters from a file
  {GREEN}--no-spaces{RESET}           Exclude spaces and whitespace characters
  {GREEN}-o, --output <PATH>{RESET}   Save generated passwords to a file
  {GREEN}-h, --help{RESET}            Show this help message

{BOLD}{YELLOW}EXAMPLES:{RESET}
  passgen -l 20 -c 5
  passgen -l 12 -s ld
  passgen --char-file symbols.txt --no-spaces -o passwords.txt"
    );
}

fn colorize_password(pwd: &str) -> String {
    let mut colored = String::with_capacity(pwd.len() * 6);
    for ch in pwd.chars() {
        if ch.is_ascii_digit() {
            colored.push_str(CYAN);
            colored.push(ch);
            colored.push_str(RESET);
        } else if ch.is_ascii_alphabetic() {
            colored.push(ch);
        } else {
            colored.push_str(MAGENTA);
            colored.push(ch);
            colored.push_str(RESET);
        }
    }
    colored
}

fn main() {
    let args: Vec<String> = env::args().skip(1).collect();

    let mut length: usize = 16;
    let mut count: usize = 1;
    let mut sets = String::from("ludp");
    let mut custom_chars: Option<String> = None;
    let mut char_file: Option<String> = None;
    let mut no_spaces = false;
    let mut output_file: Option<String> = None;

    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "-h" | "--help" => {
                print_help();
                return;
            }
            "-l" | "--length" => {
                i += 1;
                length = args.get(i).and_then(|v| v.parse().ok()).unwrap_or_else(|| {
                    eprintln!("{RED}Error:{RESET} specify a valid number after -l");
                    process::exit(1);
                });
            }
            "-c" | "--count" => {
                i += 1;
                count = args.get(i).and_then(|v| v.parse().ok()).unwrap_or_else(|| {
                    eprintln!("{RED}Error:{RESET} specify a valid number after -c");
                    process::exit(1);
                });
            }
            "-s" | "--sets" => {
                i += 1;
                sets = args.get(i).cloned().unwrap_or_else(|| {
                    eprintln!("{RED}Error:{RESET} specify character sets (l, u, d, p) after -s");
                    process::exit(1);
                });
            }
            "--chars" => {
                i += 1;
                custom_chars = Some(args.get(i).cloned().unwrap_or_else(|| {
                    eprintln!("{RED}Error:{RESET} specify a character string after --chars");
                    process::exit(1);
                }));
            }
            "--char-file" => {
                i += 1;
                char_file = Some(args.get(i).cloned().unwrap_or_else(|| {
                    eprintln!("{RED}Error:{RESET} specify a file path after --char-file");
                    process::exit(1);
                }));
            }
            "--no-spaces" => {
                no_spaces = true;
            }
            "-o" | "--output" => {
                i += 1;
                output_file = Some(args.get(i).cloned().unwrap_or_else(|| {
                    eprintln!("{RED}Error:{RESET} specify an output file path after -o");
                    process::exit(1);
                }));
            }
            other => {
                eprintln!("{RED}Unknown argument:{RESET} '{}'. Use --help for usage.", other);
                process::exit(1);
            }
        }
        i += 1;
    }

    let mut alphabet = String::new();

    if let Some(path) = char_file {
        let content = fs::read_to_string(&path).unwrap_or_else(|e| {
            eprintln!("{RED}Error reading file '{path}':{RESET} {e}");
            process::exit(1);
        });
        alphabet.push_str(&content);
    } else if let Some(chars) = custom_chars {
        alphabet.push_str(&chars);
    } else {
        for ch in sets.chars() {
            match ch {
                'l' => alphabet.push_str("abcdefghijklmnopqrstuvwxyz"),
                'u' => alphabet.push_str("ABCDEFGHIJKLMNOPQRSTUVWXYZ"),
                'd' => alphabet.push_str("0123456789"),
                'p' => alphabet.push_str("!@#$%^&*()-_=+[]{}|;:,.<>?/~"),
                _ => {
                    eprintln!("{RED}Invalid set flag:{RESET} '{}'", ch);
                    process::exit(1);
                }
            }
        }
    }

    let mut pool: Vec<char> = alphabet
        .chars()
        .filter(|c| if no_spaces { !c.is_whitespace() } else { *c != '\n' && *c != '\r' })
        .collect();

    pool.sort_unstable();
    pool.dedup();

    if pool.is_empty() || length == 0 {
        eprintln!("{RED}Error:{RESET} character pool is empty or length is 0.");
        process::exit(1);
    }

    let mut rng = rand::thread_rng();
    let mut results = Vec::with_capacity(count);

    for _ in 0..count {
        let password: String = (0..length)
            .map(|_| *pool.choose(&mut rng).unwrap())
            .collect();
        results.push(password);
    }

    if let Some(out_path) = output_file {
        let plain_text = results.join("\n");
        fs::write(&out_path, format!("{}\n", plain_text)).unwrap_or_else(|e| {
            eprintln!("{RED}Error writing to '{out_path}':{RESET} {e}");
            process::exit(1);
        });
        println!("{GREEN}Saved {count} password(s) to:{RESET} {out_path}");
    } else {
        let use_color = io::stdout().is_terminal();
        for pwd in results {
            if use_color {
                println!("{}", colorize_password(&pwd));
            } else {
                println!("{}", pwd);
            }
        }
    }
}

